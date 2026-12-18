"""P5: change-over. Fake models; real gate, real subprocess versions, real HTTP between door and runtime."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from door import App, Store, tool_deliver
from harness.changeover import ChangeError, ChangeOver, revise_mold, semver
from harness.gate import Gate
from harness.ledger import Ledger
from harness.llm import FakeLLM
from harness.mold import Mold, Rule
from harness.router import Router
from harness.stages import Pipeline
from harness.traffic import attach
from test_harness_p4 import GOOD, STRONG, MOLD, case

ORDER = "Orders of more than 5 units now wait for approval instead of more than 10."
GOOD2 = GOOD.replace("qty > 10", "qty > 5")
REVISION = {"changed": [{"id": "R2", "text": "An order of more than 5 units waits for approval in #approvals; exactly 5 does not."}],
            "added": [], "removed": [], "questions": []}


def checks_v2():
    cs = []
    for c in STRONG["cases"]:
        c = json.loads(json.dumps(c))
        w = c.get("world", {}).get("shop_get_order")
        if w:
            q = w["quantity"]
            w["quantity"] = {5: 3, 10: 5, 11: 6}.get(q, q)
            for call in c["expect"].get("calls", []):
                if "quantity" in call["args"]:
                    call["args"]["quantity"] = w["quantity"]
                if "amount" in call["args"]:
                    call["args"]["amount"] = w["quantity"]
        cs.append(c)
    return {"cases": cs}


def fake(builder_code=GOOD2, revision=REVISION, fail_revision=False):
    def fn(system, prompt, model):
        if "revise" in system:
            return "no json here" if fail_revision else "```json\n" + json.dumps(revision) + "\n```"
        if "FAITHFUL" in prompt:  # the carried-over boundary check for 10 units predates the change
            return json.dumps({"verdicts": [{"id": "c-r1-10", "verdict": "wrong", "reason": "limit is now 5"}]})
        if "examiner" in system:
            return "```json\n" + json.dumps(checks_v2()) + "\n```"
        return "```python\n" + builder_code + "\n```"
    return FakeLLM(fn)


class Reports:
    def __init__(self, fail=0):
        self.calls, self.fail = [], fail

    def call(self, tool, args):
        if self.fail > 0:
            self.fail -= 1
            raise RuntimeError("timeout")
        self.calls.append((tool, args))
        return {"ok": True}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        v1 = self.d / "products/toy-shop/v1/rules.py"
        v1.parent.mkdir(parents=True)
        v1.write_text(GOOD)
        MOLD.save(self.d / "molds/toy-shop/mold.yaml")
        self.state = self.d / "s.sqlite"
        self.store = Store(self.state)
        self.app = App("s", self.store, "repo")
        self.tr = attach(self.app, self.store, "toy-shop", {1: str(v1)}, self.state, out_dir=self.d / "deliveries")
        self.dep = self.tr.deployer
        self.dep.require_gate = True
        self.dep.mark_gated("toy-shop", 1)

    def tearDown(self):
        self.dep.stop_all()
        self.tmp.cleanup()

    def changer(self, llm=None, **kw):
        self.llm = llm or fake()
        router = Router(root=self.d / "ledger", defaults={s: ("h", "builder-m") for s in ("analyse", "plan", "implement", "evaluate")}
                        | {"examine": ("h", "examiner-m")})
        self.ledger = Ledger(self.d / "ledger")
        pipe = Pipeline(router=router, ledger=self.ledger, llm_for=lambda h, m: self.llm, gate=Gate(self.d / "gate"),
                        products=self.d / "products", workroot=self.d / "work", checks_store=self.d / "checks",
                        commit_fn=lambda mold, path, verdict: "abc1234")
        return ChangeOver(store=self.store, deployer=self.dep, pipeline=pipe, router=router, ledger=self.ledger,
                          llm_for=lambda h, m: self.llm, molds=self.d / "molds", releases=self.d / "releases", **kw)

    def sched(self, rid):
        return tool_deliver(self.app, {"request_id": rid, "product_id": "toy-shop", "kind": "schedule.daily",
                                       "virtual_now": "2026-12-19T09:00:00Z", "payload": {}})

    def run_change(self, co, world=None):
        return co.run(order_id="o-change", product="toy-shop", request_text=ORDER, world=world, run_id="run-1")


class MoldRevision(unittest.TestCase):
    def test_only_named_rules_change_and_the_source_is_the_order(self):
        new = revise_mold(MOLD, REVISION, "o9", 2)
        self.assertEqual(new.version, 2)
        self.assertEqual(new.rule("R2").source, "change:o9")
        self.assertIn("5 units", new.rule("R2").text)
        self.assertEqual(new.rule("R1").text, MOLD.rule("R1").text)
        self.assertEqual(new.rule("D-hand-off").is_default, True)
        self.assertEqual([r.id for r in new.rules], [r.id for r in MOLD.rules])

    def test_unknown_rule_is_refused(self):
        with self.assertRaises(ChangeError):
            revise_mold(MOLD, {"changed": [{"id": "R99", "text": "x"}]}, "o", 2)

    def test_semver(self):
        self.assertEqual((semver(1), semver(2), semver(3)), ("1.0.0", "1.1.0", "1.2.0"))


class Changeover(Base):
    def test_change_goes_live_and_is_reported_once_with_the_commit(self):
        world = Reports()
        out = self.run_change(self.changer(), world)
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.dep.live("toy-shop"), 2)
        self.assertEqual(world.calls, [("report_change_live", {"order_id": "o-change", "version": "1.1.0", "commit_sha": "abc1234"})])
        self.assertEqual(out["diff"], {"added": [], "removed": [], "changed": ["R2"]})
        rec = [json.loads(l) for l in (self.d / "releases/toy-shop.jsonl").read_text().splitlines()]
        self.assertEqual((rec[0]["version"], rec[0]["previous"], rec[0]["reported"], rec[0]["commit"]), (2, 1, True, "abc1234"))
        self.assertTrue((self.d / "gate/toy-shop/2.json").exists())
        self.assertEqual(Mold.load(self.d / "molds/toy-shop/mold.yaml").version, 2)
        self.assertTrue((self.d / "molds/toy-shop/mold.v1.yaml").exists())
        stages = [r["stage"] for r in self.ledger.rows("toy-shop")]
        for s in ("change-analyse", "examine", "implement", "evaluate", "deploy", "report"):
            self.assertIn(s, stages)

    def test_old_version_serves_until_the_new_one_is_live_and_nothing_is_dropped(self):
        results, errors, stop = {}, [], threading.Event()

        def traffic():
            i = 0
            while not stop.is_set():
                i += 1
                try:
                    results[i] = self.sched(f"t{i}")
                except Exception as exc:
                    errors.append(exc)
        th = threading.Thread(target=traffic)
        th.start()
        out = self.run_change(self.changer(), Reports())
        stop.set()
        th.join()
        self.assertTrue(out["ok"], out)
        self.sched("after")
        self.assertEqual(errors, [])
        rows = [json.loads(l) for f in (self.d / "deliveries").glob("*.jsonl") for l in f.read_text().splitlines()]
        self.assertEqual(len(rows), len(results) + 1)
        self.assertEqual({r["served_by_version"] for r in rows} - {1, 2}, set())
        self.assertEqual(rows[-1]["served_by_version"], 2)
        self.assertEqual(rows[0]["served_by_version"], 1)

    def test_ticket_opened_before_the_change_stays_on_the_old_version(self):
        self.sched("early")
        self.tr.pin("tk-old", 1)
        self.run_change(self.changer(), Reports())
        self.assertEqual(self.tr.route("ticket.created", {"ticket_id": "tk-old"})[0], 1)
        self.assertEqual(self.tr.route("ticket.created", {"ticket_id": "tk-new"})[0], 2)

    def test_failed_gate_keeps_the_old_version_and_reports_nothing(self):
        world = Reports()
        bad = GOOD2.replace("qty > 5", "qty >= 5")
        co = self.changer(fake(builder_code=bad))
        co.pipeline.max_attempts = 1
        out = self.run_change(co, world)
        self.assertFalse(out["ok"])
        self.assertEqual(out["stage"], "gate")
        self.assertEqual(self.dep.live("toy-shop"), 1)
        self.assertEqual(world.calls, [])
        self.assertFalse((self.d / "releases/toy-shop.jsonl").exists())
        self.assertEqual(Mold.load(self.d / "molds/toy-shop/mold.yaml").version, 1)

    def test_unreadable_change_order_changes_nothing(self):
        out = self.run_change(self.changer(fake(fail_revision=True)), Reports())
        self.assertEqual((out["ok"], out["stage"], out["live"]), (False, "analyse", 1))

    def test_an_order_that_changes_no_rule_is_not_released(self):
        out = self.run_change(self.changer(fake(revision={"changed": [], "added": [], "removed": []})), Reports())
        self.assertFalse(out["ok"])
        self.assertIn("no rule", out["why"])

    def test_report_is_retried_and_failure_is_not_hidden(self):
        world = Reports(fail=2)
        co = self.changer(report_retries=3)
        import harness.changeover as mod
        mod.time.sleep = lambda s: None
        out = self.run_change(co, world)
        self.assertTrue(out["ok"])
        self.assertEqual(len(world.calls), 1)

    def test_report_that_never_works_is_recorded_as_not_reported(self):
        import harness.changeover as mod
        mod.time.sleep = lambda s: None
        out = self.run_change(self.changer(report_retries=2), Reports(fail=5))
        self.assertFalse(out["ok"])
        self.assertEqual(out["stage"], "report")
        self.assertEqual(self.dep.live("toy-shop"), 2)  # it IS live; the record says it was not reported
        rec = json.loads((self.d / "releases/toy-shop.jsonl").read_text().splitlines()[0])
        self.assertFalse(rec["reported"])

    def test_released_file_must_be_the_file_the_gate_approved(self):
        co = self.changer()
        real = co.pipeline._release

        def tamper(mold, b, verdict, attempt):
            out = real(mold, b, verdict, attempt)
            Path(out["path"]).write_text(out_src := Path(out["path"]).read_text() + "\n# edited after the gate\n")
            return out
        co.pipeline._release = tamper
        out = self.run_change(co, Reports())
        self.assertFalse(out["ok"])
        self.assertEqual(self.dep.live("toy-shop"), 1)

    def test_door_runs_a_change_order_through_the_changeover(self):
        from door import run_change
        self.app.changeover = self.changer()
        self.store.create_order({"order_id": "o-change", "kind": "change", "product_id": "toy-shop", "run_id": "run-1",
                                 "request_text": ORDER, "world_json": "{}", "virtual_now": "2026-12-19T10:00:00",
                                 "accepted_json": "{}"})
        run_change(self.app, self.store.order_view("o-change")["row"])
        v = self.store.order_view("o-change")
        self.assertEqual((v["state"], v["release"]["version"]), ("live", "1.1.0"))
        self.assertEqual(self.app.live_version, 2)

    def test_door_marks_the_order_failed_when_the_change_does_not_go_live(self):
        from door import run_change
        self.app.changeover = self.changer(fake(fail_revision=True))
        self.store.create_order({"order_id": "o-change", "kind": "change", "product_id": "toy-shop", "run_id": "run-1",
                                 "request_text": ORDER, "world_json": "{}", "virtual_now": "2026-12-19T10:00:00",
                                 "accepted_json": "{}"})
        run_change(self.app, self.store.order_view("o-change")["row"])
        self.assertEqual(self.store.order_view("o-change")["state"], "failed")
        self.assertEqual(self.dep.live("toy-shop"), 1)


if __name__ == "__main__":
    unittest.main()
