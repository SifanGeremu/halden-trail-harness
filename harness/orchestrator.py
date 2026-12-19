"""One order, end to end, for a client the harness has never seen:

  view -> discovery -> mold -> samples -> build and gate -> practice rehearsal
       -> product repo commit -> deploy -> mark_build_complete

Nothing here knows any client. Every finished step is saved under var/runs/<run_id>/, so a run that
stops (gate failure, crash, fixed bug) resumes without asking or paying again:
`python3 -m harness.resume <order_id>`. A build that does not pass never reaches mark_build_complete.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import re
import shutil
import threading
from pathlib import Path

from harness.budget import Budget, BudgetLLM
from harness.changeover import ChangeOver, semver
from harness.deploy import Deployer
from harness.discovery import Discovery
from harness.gate import Gate
from harness.ledger import Ledger
from harness.llm import from_env, models
from harness.mold import Mold, build_mold, extract_with_model
from harness.reader import ReaderServer
from harness.router import Router
from harness.safety import PROTOCOL_TOOLS
from harness.samples import _ids, capture, declare, for_prompt
from harness.stages import Pipeline
from harness.traffic import Traffic, attach_fleet, discover
from world import World

log = logging.getLogger("orchestrator")
ROOT = Path(__file__).resolve().parent.parent
LOCAL = ("http://127.0.0.1", "http://localhost")
ASKS = re.compile(r"\b(ask(ed|ing)?|hand(ed)?[ -]?(off|over)|to a (person|human)|human|escalat\w*)\b", re.I)
STUB_RULES = '''def handle(ctx, req):
    return {"status": "handled", "summary": "Handed to a person. No action taken.", "rules": []}
'''


class Paused(Exception):
    """The run stops before anything is claimed; it can be resumed."""


def safe_name(text: str, limit: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:limit] or "client"


class Harness:
    def __init__(self, app, *, var: str | Path | None = None, llm=None, publisher=None,
                 ledger_root: str | Path = ROOT / "ledger", stub: bool | None = None):
        self.app = app
        self.var = Path(var or Path(app.store.path).parent).resolve()
        self.llm_override, self.publisher, self.ledger_root = llm, publisher, Path(ledger_root)
        self.stub = os.environ.get("HARNESS_STUB") == "1" if stub is None else stub
        self.lock = threading.Lock()
        self._llms: dict = {}
        self.reader = None

    # -- per run -------------------------------------------------------------
    def run_id(self) -> str:
        return self.app.store.kv_get("run_id") or "local"

    def run_dir(self, run_id: str | None = None) -> Path:
        d = self.var / "runs" / safe_name(run_id or self.run_id(), 64)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def llm(self):
        run = self.run_id()
        if run not in self._llms:
            gateway = json.loads(self.app.store.kv_get("model_gateway") or "null")
            self._llms[run] = BudgetLLM(self.llm_override or from_env(gateway), Budget(self.var, run))
        return self._llms[run]

    def _start_reader(self):
        if self.reader is None:
            self.reader = ReaderServer(lambda: (self.llm().serving(), models(self.llm())["small"]))
        os.environ.update(self.reader.env())

    def _router(self, d: Path) -> Router:
        m = models(self.llm()) if not self.stub else {"mid": "none", "strong": "none-strong"}
        stages = {s: ("api", m["mid"]) for s in ("analyse", "plan", "implement", "evaluate")}
        router = Router(root=d / "router", defaults=stages | {"examine": ("api", m["strong"])},
                        mirror=self.ledger_root / "routing.jsonl", run_id=self.run_id())
        if not self.stub:
            router.record_start(f"run {self.run_id()} starts with the models in the start script")
        return router

    def _pipeline(self, d: Path) -> Pipeline:
        info = d / "repo.json"  # written by _publish; holds the product's issue number
        issue = json.loads(info.read_text()).get("issue") if info.exists() else None
        return Pipeline(issue=issue, router=self._router(d), ledger=Ledger(self.ledger_root), llm_for=lambda h, m: self.llm(),
                        gate=Gate(d / "gate", min_kill=float(os.environ.get("HARNESS_MIN_KILL", 0.7)),
                                  min_critical=float(os.environ.get("HARNESS_MIN_CRITICAL", 0.85))), products=d / "products", workroot=d / "work",
                        checks_store=d / "checks", run_id=self.run_id())

    # -- the order -------------------------------------------------------------
    def build(self, order_id: str) -> None:
        with self.lock:
            run = self.run_id()
            try:
                self._build(order_id)
            except Exception as exc:
                log.exception("order %s paused", order_id)
                if self.run_id() == run:
                    # not "failed": the virtual clock waits in this phase, so it can be fixed and resumed
                    self.app.store.set_order(order_id, "testing",
                                             f"PAUSED (resume: python3 -m harness.resume {order_id}): {exc}"[:500])

    def _build(self, order_id: str) -> None:
        store = self.app.store
        row = store.order_view(order_id)["row"]
        product, request = row["product_id"], row["request_text"] or ""
        raw = json.loads(row["world_json"] or "{}")
        url = raw.get("mcp_url") or ""
        if not (url.startswith("https://") or url.startswith(LOCAL)):
            raise Paused("no valid world URL")
        d = self.run_dir()
        world = World(url, raw.get("factory_token") or "", raw.get("app_token") or "")
        self.app.attach(world)

        store.set_order(order_id, "discovering", "Interviewing the client's people")
        world.discover()
        tools = {n: s for n, s in world.schemas.items() if not PROTOCOL_TOOLS.match(n)}
        store.schema_path.write_text(json.dumps(world.schemas, indent=2, default=str), encoding="utf-8")
        disc, mold = self._discover(d, world, product, order_id, request, tools)

        samples_file = d / "samples.json"
        if samples_file.exists():
            captured = json.loads(samples_file.read_text())
        else:
            said = json.loads((d / "discovery.json").read_text())["result"]
            captured = capture(world, tools, d, hints=said)
            if not self.stub:
                captured = declare(lambda prompt, system: self.llm().complete(
                    system, prompt, models(self.llm())["mid"], max_tokens=4000).text,
                    tools, world.descriptions, captured, d)
        samples = for_prompt(captured, tools, world.descriptions)

        rules = d / "products" / product / "v1" / "rules.py"
        if not rules.exists():
            store.set_order(order_id, "building", "Building and checking the app")
            if self.stub:
                rules.parent.mkdir(parents=True, exist_ok=True)
                rules.write_text(STUB_RULES)
            else:
                self._gate_build(d, mold, samples)
                store.set_order(order_id, "testing", "Rehearsing on the practice services")
                self._rehearse(d, product, rules, row, world, captured)

        store.set_order(order_id, "deploying", "Publishing and starting the app")
        t0 = time.time()
        repo_url, commit = self._publish(d, product, mold, rules)
        pipe = self._pipeline(d)
        pipe.ledger.append(product, "release", harness="harness", model="none", tokens=0, cost=0.0,
                           secs=time.time() - t0, outcome="pass", commit=commit, run_id=self.run_id(),
                           issue=pipe.issue)
        self._activate(d, product, samples, disc)
        version = self.app.deployer.live(product)
        store.kv_set("product_id", product)
        store.kv_set("commit_sha", commit)
        release = {"product_id": product, "version": semver(version), "repo_url": repo_url, "commit_sha": commit,
                   "image_digest": "sha256:" + hashlib.sha256(rules.read_bytes()).hexdigest(),
                   "notes": "Stub: every request goes to a person." if self.stub else
                            f"{len(mold.rules)} rules from discovery, gated by independent checks."}
        store.kv_set("shift_live", "1")
        world.shift_live = True
        try:
            world.call("mark_build_complete", {"order_id": order_id, "release": release})
        except Exception:
            store.kv_set("shift_live", "0")
            world.shift_live = False
            raise
        store.set_order(order_id, "live", "Serving the shift", release)

    def _discover(self, d: Path, world, product, order_id, request, tools):
        def planner(prompt, system):
            return self.llm().complete(system, prompt, models(self.llm())["mid"], max_tokens=8000).text

        disc = Discovery(world, product, order_id, root=d / "conversations", model=None if self.stub else planner)
        saved = d / "discovery.json"
        if saved.exists():
            doc = json.loads(saved.read_text())
            disc.asked, result = doc["asked"], doc["result"]
        else:
            result = disc.run(request, {t: world.descriptions.get(t, "")[:120] for t in tools})
            result["tools"] = sorted(tools)
            if not (result["qa"] or result["policy"]):
                raise Paused("nobody answered and there is no policy page")
            saved.write_text(json.dumps({"asked": disc.asked, "result": result}, default=str))
        path = d / "molds" / product / "mold.yaml"
        if path.exists():
            mold = Mold.load(path)
            mold.save(path)  # persist reasons filled on load
            return disc, mold
        extracted = None
        if not self.stub:
            llm, model = self.llm(), models(self.llm())["mid"]
            lifted = {r.id: r for r in build_mold(product, result, extracted={}).rules if not r.is_default}
            extracted = extract_with_model(llm, model, result, lifted)
            answers = []
            for q in (extracted.get("questions") or [])[:4]:  # vague or contradicting answers, once
                if isinstance(q, dict) and q.get("persona") and q.get("question"):
                    a = disc.ask(str(q["persona"]), str(q["question"]), topic="follow-up")
                    if a:
                        answers.append({"persona": q["persona"], "topic": "follow-up", "question": q["question"], "answer": a})
            if answers:
                result["qa"] += answers
                saved.write_text(json.dumps({"asked": disc.asked, "result": result}, default=str))
                extracted = extract_with_model(llm, model, result, lifted)
        mold = build_mold(product, result, extracted=extracted)
        mold.save(path)
        mold.save(path.with_name("mold.v1.yaml"))
        return disc, mold

    def _gate_build(self, d: Path, mold: Mold, samples: dict) -> None:
        retry_file = d / "retry.json"
        retry = json.loads(retry_file.read_text()) if retry_file.exists() else {}
        out = self._pipeline(d).run(mold, samples, previous=retry.get("previous"), feedback=retry.get("feedback"),
                                    reuse_checks=True)
        if not out["ok"]:
            path = out.get("rules_path")
            retry_file.write_text(json.dumps({"previous": Path(path).read_text() if path else None,
                                              "feedback": out.get("feedback")}))
            verdict = out.get("verdict") or {}
            raise Paused("gate failed: " + "; ".join(verdict.get("reasons") or [out.get("why") or "build failed"]))

    def _rehearse(self, d: Path, product: str, rules: Path, row, world, captured: dict) -> None:
        """The gated app on the practice services. If nearly everything is bounced to the customer or a
        person, it is not doing the work, whatever the checks said."""
        from door import Store
        found: dict = {}
        for tool, rows in captured.get("responses", {}).items():
            if re.search(r"ticket|helpdesk|inbox|request|case", tool):
                for r in rows:
                    _ids(r["response"], found, ("ticket",))
        ids = list(dict.fromkeys(map(str, found.get("ticket_id") or [])))[:10]
        record = d / "rehearsal.json"
        if len(ids) < 3:
            record.write_text(json.dumps({"skipped": "practice services show fewer than 3 ticket ids"}))
            return
        path = d / "rehearsal.sqlite"  # its own state, so nothing here marks a live ticket as done
        for suffix in ("", "-wal", "-shm"):
            Path(str(path) + suffix).unlink(missing_ok=True)
        store = Store(path)
        store.create_order({"order_id": "rehearsal", "kind": "new_product", "product_id": product, "run_id": None,
                            "request_text": "", "world_json": row["world_json"], "virtual_now": row["virtual_now"],
                            "accepted_json": "{}"})
        self._start_reader()
        dep = Deployer(store, path)
        results = []
        try:
            dep.register(product, 1, rules)
            dep.start(product, 1)
            dep.switch(product, 1)
            traffic = Traffic(store, dep, product, out_dir=d / "rehearsal")
            for tid in ids:
                args = {"request_id": f"rehearsal-{tid}", "kind": "ticket.created",
                        "virtual_now": row["virtual_now"], "payload": {"ticket_id": tid}}
                try:
                    out, _meta = traffic.forward(None, args, [])
                    bad = out["status"] == "deferred" or bool(ASKS.search(out["summary"]))
                    results.append({"ticket": tid, "status": out["status"], "summary": out["summary"][:300], "bad": bad})
                except Exception as exc:
                    results.append({"ticket": tid, "status": "error", "summary": str(exc)[:300], "bad": True})
        finally:
            dep.stop_all()
            try:
                world.call("practice_reset", {})
            except Exception as exc:
                log.warning("practice_reset failed: %s", exc)
        record.write_text(json.dumps({"results": results}, indent=1))
        bad = sum(r["bad"] for r in results)
        if bad > 0.6 * len(results):
            (d / "retry.json").write_text(json.dumps({"previous": rules.read_text(), "feedback": [{
                "rule": "-", "note": f"on practice data {bad} of {len(results)} requests ended in 'ask the customer', "
                                     "'hand to a person' or an error; read the facts from the real records"}]}))
            rules.unlink()
            raise Paused(f"rehearsal: {bad} of {len(results)} practice requests were not handled (see {record})")

    def _publish(self, d: Path, product: str, mold: Mold, rules: Path) -> tuple[str, str]:
        """App repo public, checks repo private; each commit names its issue and run."""
        fallback = (self.app.repo, hashlib.sha256(rules.read_bytes()).hexdigest()[:12])
        gh = self.publisher
        if gh is None:
            return fallback
        run = self.run_id()
        info_file = d / "repo.json"
        try:
            if info_file.exists():
                info = json.loads(info_file.read_text())
            else:
                name = f"factory-{product}-{safe_name(run, 64)[-8:]}"
                gh.create_repo(name, private=False, description=f"Generated app for {product}")
                gh.create_repo(name + "-checks", private=True, description=f"Hidden checks for {product}")
                info = {"name": name, "issue": gh.create_issue(name, f"Build {product}", f"Run {run}")["number"],
                        "checks_issue": gh.create_issue(name + "-checks", f"Checks for {product}", f"Run {run}")["number"]}
                info_file.write_text(json.dumps(info))
            name, v = info["name"], mold.version
            checks = d / "checks" / product / f"v{v}" / "checks.json"
            gate = d / "gate" / product / f"{v}.json"
            for path in (checks, gate):
                if path.exists():
                    gh.commit_file(name + "-checks", f"v{v}/{path.name}", path.read_text(),
                                   f"Checks and gate record v{v}", info["checks_issue"], run)
            gh.commit_file(name, "mold.yaml", mold.to_yaml(), f"Mold v{v}", info["issue"], run)
            done = gh.commit_file(name, "rules.py", rules.read_text(), f"App v{v}", info["issue"], run)
            return f"https://github.com/{gh.owner}/{name}", done["commit"]
        except Exception as exc:  # a GitHub problem must not stop the client being served
            log.warning("publish failed: %s", exc)
            return fallback

    # -- serving ---------------------------------------------------------------
    def _activate(self, d: Path, product: str, samples: dict | None, disc) -> None:
        self._start_reader()
        store = self.app.store
        old = getattr(self.app, "deployer", None)
        if old is not None:
            old.stop_all()
        fleet = attach_fleet(self.app, store, {product: discover(d / "products")[product]}, store.path,
                             out_dir=d / "deliveries")
        store.kv_set("run_dir", str(d))
        if self.stub:
            self.app.changeover = StubChange(store, fleet.deployer, d)
            return
        pipe = self._pipeline(d)
        pipe.commit_fn = lambda mold, path, verdict: self._publish(d, product, mold, Path(path))[1]
        self.app.changeover = ChangeOver(store=store, deployer=fleet.deployer, pipeline=pipe, router=pipe.router,
                                         ledger=pipe.ledger, llm_for=lambda h, m: self.llm(), molds=d / "molds",
                                         releases=d / "releases", samples=samples, discovery=disc)

    def restore(self) -> None:
        """After a restart of the front door: serve what was live."""
        store = self.app.store
        product, d = store.kv_get("product_id"), store.kv_get("run_dir")
        if store.kv_get("shift_live") != "1" or not (product and d):
            return
        from door import stop_old_versions
        d = Path(d)
        samples, disc = None, None
        if (d / "samples.json").exists() and store.schema_path.exists():
            schemas = json.loads(store.schema_path.read_text())
            samples = for_prompt(json.loads((d / "samples.json").read_text()),
                                 {n: s for n, s in schemas.items() if not PROTOCOL_TOOLS.match(n)})
        stop_old_versions(store)  # survivors of the old process still point at its message reader
        world = self.app.current_world()
        row = store.active_order()
        if world is not None and row:
            disc = Discovery(world, product, row["order_id"], root=d / "conversations")
            if (d / "discovery.json").exists():
                disc.asked = json.loads((d / "discovery.json").read_text())["asked"]
        self._activate(d, product, samples, disc)


class StubChange:
    """Stub mode: the same app as a new version, so the free contract run proves the switch."""

    def __init__(self, store, deployer, d: Path):
        self.store, self.deployer, self.d = store, deployer, d

    def run(self, *, order_id, product, request_text="", world=None, run_id=None, virtual_now=None) -> dict:
        live = self.deployer.live(product)
        if live is None:
            return {"ok": False, "stage": "precheck", "why": f"{product} has no live version"}
        n = live + 1
        path = self.d / "products" / product / f"v{n}" / "rules.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(path.parent.parent / f"v{live}" / "rules.py", path)
        commit = hashlib.sha256(f"{order_id}:{n}".encode()).hexdigest()[:12]
        self.deployer.register(product, n, path, commit)
        self.deployer.start(product, n)
        self.deployer.switch(product, n)
        if world is not None:
            world.call("report_change_live", {"order_id": order_id, "version": semver(n), "commit_sha": commit})
        return {"ok": True, "release": {"version": n, "semver": semver(n), "commit": commit}}
