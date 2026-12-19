"""The examiner writes checks from the mold. It is never the builder: different model, and its
output goes to a checks store the builder's workdir has no path to."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from harness.contract import CHECK_FORMAT, STATUS_MEANINGS
from harness.mold import Mold
from harness.safety import problems

SYSTEM = ("You are an independent examiner. You have never seen the implementation. "
          "You write checks from the client's rules only, to catch wrong money, missed approvals and missed hand-offs.")


def _json(text: str):
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        raise ValueError("no JSON in examiner reply")
    return json.loads(m.group(1))


STATUSES = {"handled", "deferred", "rejected"}


def _paths(x, prefix="") -> set:
    if isinstance(x, dict):
        if "__error__" in x:
            return set()
        if "__by__" in x:
            return set().union(set(), *(_paths(v, prefix) for k, v in x.items() if k != "__by__"))
        return {prefix + k for k in x} | set().union(set(), *(_paths(v, f"{prefix}{k}.") for k, v in x.items()))
    if isinstance(x, list):
        return set().union(set(), *(_paths(v, prefix) for v in x))
    return set()


def invented(case: dict, captured: dict, schemas: dict) -> list[str]:
    """Fields and arguments a check uses that the real service does not have."""
    bad = []
    for tool, scripted in (case.get("world") or {}).items():
        real = set().union(set(), *(_paths(r["response"]) for r in (captured or {}).get(tool, [])))
        if real:
            bad += [f"{tool} response field {p}" for p in sorted(_paths(scripted) - real)]
    for call in (case.get("expect") or {}).get("calls") or []:
        tool, args = call.get("tool"), call.get("args") or {}
        if tool in (schemas or {}):
            partial = dict(schemas[tool] or {}, required=[])
            bad += problems(tool, args, partial)
    return bad


def valid_case(c, tools: set | None = None) -> bool:
    """A malformed or impossible check would fail every correct build, so it is dropped and re-asked."""
    ok = (isinstance(c, dict) and c.get("id") and c.get("kind") and isinstance(c.get("expect"), dict)
          and c["expect"] and isinstance(c.get("payload", {}), dict) and isinstance(c.get("world", {}), dict))
    if not ok:
        return False
    exp = c["expect"]
    if "status" in exp and exp["status"] not in STATUSES:
        return False
    if tools:
        used = {x.get("tool") for x in exp.get("calls") or [] if isinstance(x, dict)} | set(exp.get("no_calls") or []) \
            | set(exp.get("call_counts") or {}) | set(c.get("world") or {})
        if not used <= tools:
            return False
    return True


LISTING = re.compile(r"(^|_)(search|list|find)(_|$)")
LOOKUP = re.compile(r"(^|_)(get|read|fetch)(_|$)")
LOOKUPS = ("\n\nThe app reads real records, so every case's `world` MUST answer the reads it needs. A delivery payload "
           "carries only ids: put the message text and other details in the record that id looks up, not only in "
           "the payload. Script every lookup by an id in the payload, including in cases with earlier steps.")


def unanswered(case: dict, schemas: dict) -> list[str]:
    """Record lookups an app must make from the ids it is handed, which the check does not answer."""
    payloads = [case.get("payload") or {}] + [s.get("payload") or {} for s in case.get("steps") or []]
    out = []
    money = bool(case.get("money"))
    for tool, schema in (schemas or {}).items():
        need = (schema or {}).get("required") or []
        if (LOOKUP.search(tool) and need and all(p.endswith("_id") for p in need) and tool not in (case.get("world") or {})
                and any(all(p in payload for p in need) for payload in payloads)
                # a case that moves no money need only answer the records its ids name, not every ledger keyed on them
                and (money or any(p[:-3] in tool for p in need))):
            out.append(tool)
    return out


def with_empty_listings(case: dict, captured: dict) -> dict:
    """A search the check says nothing about finds nothing, in the real response's shape."""
    world = dict(case.get("world") or {})
    for tool, rows in (captured or {}).items():
        if tool in world or not LISTING.search(tool) or not rows:
            continue
        real = rows[0].get("response")
        if isinstance(real, list):
            world[tool] = []
        elif isinstance(real, dict) and any(isinstance(v, list) for v in real.values()):
            world[tool] = {k: [] if isinstance(v, list) else v for k, v in real.items()}
    return dict(case, world=world)


def prompt_view(samples: dict) -> dict:
    return {k: v for k, v in samples.items() if not k.startswith("_")}


class Examiner:
    def __init__(self, llm, model: str, store: str | Path = "checks_store"):
        self.llm, self.model, self.store = llm, model, Path(store)
        self.tools, self.facts = None, []

    def path(self, product: str, version: int) -> Path:
        return self.store / product / f"v{version}" / "checks.json"

    def _accept(self, got: list, samples: dict | None) -> list:
        s = samples or {}
        names = {f["name"] for f in self.facts}
        captured = s.get("captured_responses") or {}
        return [with_empty_listings(c, captured) for c in got if valid_case(c, self.tools)
                and not invented(c, captured, s.get("_schemas") or {})
                and not unanswered(c, s.get("_schemas") or {})
                and set(c.get("facts") or {}) <= names]

    def write(self, mold: Mold, builder_model: str, *, rounds: int = 3, samples: dict | None = None,
              only: set | None = None, keep: list | None = None) -> dict:
        """only: write for these rules (default: every mold rule). keep: cases carried over unchanged."""
        if self.model == builder_model:
            raise ValueError("examiner and builder must use different models")
        self.tools = set((samples or {}).get("tools") or [])
        self.facts = mold.facts
        cases: list[dict] = list(keep or [])
        tokens = 0
        cost = 0.0
        want = [r for r in mold.rules if only is None or r.id in only]
        for _ in range(rounds):
            have = {p.strip() for c in cases for p in str(c.get("rule") or "").split(",") if p.strip()
                    and not (only is not None and c in (keep or []) and p.strip() in only)}
            todo = [r for r in want if r.id not in have]
            if not todo:
                break
            for batch in (todo[i:i + 3] for i in range(0, len(todo), 3)):  # a reply for every rule at once gets cut off
                tk, ct = self._batch(mold, batch, samples, cases, only, keep)
                tokens, cost = tokens + tk, cost + ct
        return self.save(mold, cases, samples, tokens, cost)

    def _batch(self, mold, batch, samples, cases, only, keep=None):
            prompt = ("Client rules (all of them):\n" + "\n".join(f"- {r.id}: {r.text}" for r in mold.rules)
                      + "\n\nWrite cases for THESE rules only:\n"
                      + "\n".join(f"- {r.id}: {r.text}" + (" [DEFAULT: nobody stated this]" if r.is_default else "") for r in batch)
                      + ("\n\nFACTS: " + json.dumps(mold.facts) if mold.facts else "")
                      + ("\n\nREAL service responses and tool parameters from the practice services. Every `world` response you write MUST use exactly these field names and units, and every asserted call arg must be a real parameter:\n"
                         + json.dumps(prompt_view(samples)) if samples else "")
                      + LOOKUPS + "\n\n" + STATUS_MEANINGS + "\n" + CHECK_FORMAT)
            rep = self.llm.complete(SYSTEM, prompt, self.model)
            try:
                got = self._accept(_json(rep.text).get("cases", []), samples)
            except ValueError:
                got = []
            seen = {c["id"] for c in cases}
            carried = {c["id"] for c in (keep or [])}
            for c in got:
                if only is not None and c.get("rule") not in only:
                    continue
                if c["id"] in seen:
                    # ponytail: rename only a carried-over id; a repeat in this write is the same check
                    renamed = f"v{mold.version}-{c['id']}"
                    if c["id"] not in carried or renamed in seen:
                        continue
                    c = dict(c, id=renamed)
                if c["id"] not in seen:
                    seen.add(c["id"])
                    cases.append(c)
            return rep.tokens, rep.cost

    def save(self, mold: Mold, cases: list, samples: dict | None, tokens: int = 0, cost: float = 0.0,
             disputed: list | None = None) -> dict:
        p = self.path(mold.product, mold.version)
        p.parent.mkdir(parents=True, exist_ok=True)
        doc = {"product": mold.product, "mold_sha": mold.sha(), "model": self.model, "cases": cases,
               "schemas": (samples or {}).get("_schemas") or {}}
        if disputed:
            doc["disputed"] = disputed
        body = json.dumps(doc, indent=1, sort_keys=True)
        p.write_text(body)
        return self.info(mold, tokens, cost)

    def info(self, mold: Mold, tokens: int = 0, cost: float = 0.0) -> dict:
        p = self.path(mold.product, mold.version)
        body = p.read_text()
        cases = json.loads(body)["cases"]
        covered = {p.strip() for c in cases for p in str(c.get("rule") or "").split(",") if p.strip()}
        return {"path": str(p), "sha": hashlib.sha256(body.encode()).hexdigest()[:12], "cases": len(cases),
                "money_cases": sum(bool(c.get("money")) for c in cases),
                "uncovered": [r.id for r in mold.rules if r.id not in covered],
                "tokens": tokens, "cost": cost}

    def replace_missing(self, mold: Mold, builder_model: str, samples: dict | None) -> dict | None:
        """A review removed a rule's last check: write a replacement, keeping the record of the dispute."""
        doc = json.loads(self.path(mold.product, mold.version).read_text())
        gone = set(self.info(mold)["uncovered"])
        if not gone:
            return None
        info = self.write(mold, builder_model, samples=samples, only=gone, keep=doc["cases"], rounds=2)
        new = json.loads(Path(info["path"]).read_text())
        new["disputed"] = doc.get("disputed", [])
        Path(info["path"]).write_text(json.dumps(new, indent=1, sort_keys=True))
        return info

    def strengthen(self, mold: Mold, survivors: list[dict]) -> int:
        """A planted bug got through. Ask for sharper checks, telling the examiner only the kind of bug
        (never the code). Returns the number of cases added."""
        p = self.path(mold.product, mold.version)
        doc = json.loads(p.read_text())
        kinds = sorted({f"{s['kind']}: {s['desc']}" for s in survivors})
        prompt = ("Our checks missed these kinds of planted bugs: " + "; ".join(kinds[:12])
                  + ".\nRules:\n" + "\n".join(f"- {r.id}: {r.text}" for r in mold.rules)
                  + "\nAdd cases with NEW ids at every boundary (exactly at, one below, one above each limit), for "
                    "each money amount, for cases where the rule must not fire, and assert the exact calls and amounts. "
                    "Use \"steps\" for a redelivery or a second ticket about the same order, so remembered state is "
                    "tested.\n"
                  + ("\nFACTS: " + json.dumps(mold.facts) if mold.facts else "")
                  + "\nExisting cases to copy the shape of (same field names, units and tool arguments):\n"
                  + json.dumps([c for c in doc["cases"] if c.get("money")][:2] + doc["cases"][:2] + doc["cases"][-2:])[:14000]
                  + "\n" + LOOKUPS + "\n\n" + STATUS_MEANINGS + "\n" + CHECK_FORMAT)
        rep = self.llm.complete(SYSTEM, prompt, self.model)
        try:
            self.tools, self.facts = getattr(self, "tools", None), mold.facts
            got = [c for c in _json(rep.text).get("cases", [])
                   if valid_case(c, self.tools) and not unanswered(c, doc.get("schemas") or {})]
        except ValueError:
            got = []
        seen = {c["id"] for c in doc["cases"]}
        new = [c for c in got if c["id"] not in seen]
        doc["cases"] += new
        p.write_text(json.dumps(doc, indent=1, sort_keys=True))
        self.last_cost = (rep.tokens, rep.cost)
        return len(new)

    def review(self, mold: Mold, check_ids: list[str]) -> dict:
        """Checks that failed in EVERY build are suspect. Ask the examiner (never the builder) whether each is a
        faithful consequence of the stated rules. Wrong or ambiguous ones are removed and recorded, not hidden."""
        p = self.path(mold.product, mold.version)
        doc = json.loads(p.read_text())
        mine = [c for c in doc["cases"] if c["id"] in set(check_ids)]
        if not mine:
            return {}
        prompt = ("Client rules:\n" + "\n".join(f"- {r.id}: {r.text}" for r in mold.rules)
                  + "\n\nEvery independent build disagreed with these checks. For each, decide whether it is a FAITHFUL "
                    "consequence of the stated rules, or WRONG (contradicts a rule or invents behaviour) or AMBIGUOUS "
                    "(the rules do not decide it). A status that contradicts the fixed status meanings below is WRONG, "
                    "even where a rule sets a ticket's own status (that is a service call, not the handle() status).\n"
                    + STATUS_MEANINGS + "Output ONLY JSON: {\"verdicts\": [{\"id\": ..., \"verdict\": "
                    "\"faithful\"|\"wrong\"|\"ambiguous\", \"reason\": \"...\"}]}\n\nChecks:\n" + json.dumps(mine)[:30000])
        rep = self.llm.complete(SYSTEM, prompt, self.model)
        self.last_cost = (rep.tokens, rep.cost)
        try:
            vs = {v["id"]: v for v in _json(rep.text).get("verdicts", []) if isinstance(v, dict) and v.get("id")}
        except ValueError:
            return {}
        drop = {i for i, v in vs.items() if v.get("verdict") in ("wrong", "ambiguous") and i in check_ids}
        doc["cases"] = [c for c in doc["cases"] if c["id"] not in drop]
        doc.setdefault("disputed", []).extend({"id": i, "verdict": vs[i]["verdict"], "reason": str(vs[i].get("reason", ""))[:300]} for i in sorted(drop))
        p.write_text(json.dumps(doc, indent=1, sort_keys=True))
        return {i: vs[i] for i in drop}
