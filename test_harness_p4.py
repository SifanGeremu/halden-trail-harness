"""P4: builder, examiner, gate, mutation. Fake models; real subprocess check runs."""
import json
import tempfile
import unittest
from pathlib import Path

from harness.builder import Builder, scan
from harness.examiner import Examiner
from harness.gate import Gate, run_checks
from harness.ledger import Ledger
from harness.llm import FakeLLM
from harness.mold import Mold, Rule
from harness.router import Router
from harness.stages import Pipeline

MOLD = Mold("toy-shop", 1, [
    Rule("R1", "An order of 10 units or fewer is reserved at once.", "owner:q1"),
    Rule("R2", "An order of more than 10 units waits for approval in #approvals; exactly 10 does not.", "owner:q2"),
    Rule("D-hand-off", "Unclear cases go to a person.", "default", True, "nobody said"),
])

GOOD = '''
def handle(ctx, req):
    kind, p = req["kind"], req["payload"]
    if kind.startswith("schedule"):
        return {"status": "handled", "summary": "nothing due", "rules": []}
    oid = p.get("order_id")
    if not oid:
        return {"status": "deferred", "summary": "D-hand-off: sent to a person", "rules": ["D-hand-off"]}
    order = ctx.call("shop_get_order", {"order_id": oid})
    qty = int(order["quantity"])
    if qty > 10:
        ctx.effect("approval:" + oid, lambda: ctx.call("chat_request_approval", {"channel": "approvals", "amount": qty, "idempotency_key": "approval:" + oid}))
        return {"status": "deferred", "summary": "R2: above 10 waits for approval", "rules": ["R2"]}
    ctx.effect("reserve:" + oid, lambda: ctx.call("shop_reserve", {"order_id": oid, "quantity": qty, "idempotency_key": "reserve:" + oid}))
    return {"status": "handled", "summary": "R1: reserved %d" % qty, "rules": ["R1"]}
'''
BUGGY = GOOD.replace("qty > 10", "qty >= 10")


def case(cid, rule, qty, expect, money=True):
    return {"id": cid, "rule": rule, "money": money, "kind": "ticket.created", "virtual_now": "2026-12-19T09:00:00Z",
            "payload": {"order_id": "o1"}, "world": {"shop_get_order": {"quantity": qty}, "shop_reserve": {"ok": True},
                                                      "chat_request_approval": {"id": "ap1"}}, "expect": expect}


STRONG = {"cases": [
    case("c-r1-5", "R1", 5, {"status": "handled", "calls": [{"tool": "shop_reserve", "args": {"quantity": 5}}], "no_calls": ["chat_request_approval"], "summary_contains": ["R1"]}),
    case("c-r1-10", "R1", 10, {"status": "handled", "calls": [{"tool": "shop_reserve", "args": {"quantity": 10}}], "no_calls": ["chat_request_approval"]}),
    case("c-r2-11", "R2", 11, {"status": "deferred", "calls": [{"tool": "chat_request_approval", "args": {"amount": 11}}], "no_calls": ["shop_reserve"], "summary_contains": ["R2"]}),
    case("c-r2-50", "R2", 50, {"status": "deferred", "no_calls": ["shop_reserve"], "call_counts": {"chat_request_approval": 1}}),
    {"id": "c-d", "rule": "D-hand-off", "money": False, "kind": "ticket.created", "payload": {}, "expect": {"status": "deferred", "no_calls": ["shop_reserve"]}},
]}
WEAK_COVERING = {"cases": [dict(c, expect={"status": c["expect"]["status"]}, money=False) for c in STRONG["cases"]]}


NO_BOUNDARY = {"cases": [c for c in STRONG["cases"] if c["id"] in ("c-r1-5", "c-r2-50", "c-d")]}
SHARPER = {"cases": [dict(c, id=c["id"] + "-s") for c in STRONG["cases"]]}


def llm_for(builder_texts, examiner_json):
    seq = list(builder_texts)

    def fn(system, prompt, model):
        if "examiner" in system and "missed these kinds" in prompt and isinstance(examiner_json, tuple):
            return "```json\n" + json.dumps(examiner_json[1]) + "\n```"
        if "examiner" in system:
            examiner_json_ = examiner_json[0] if isinstance(examiner_json, tuple) else examiner_json
            return "```json\n" + json.dumps(examiner_json_) + "\n```"
        return "```python\n" + (seq.pop(0) if len(seq) > 1 else seq[0]) + "\n```"
    return FakeLLM(fn)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def pipe(self, builder_texts, checks, **kw):
        self.llm = llm_for(builder_texts, checks)
        router = Router(root=self.d / "ledger", defaults={s: ("h", "builder-m") for s in ("analyse", "plan", "implement", "evaluate")}
                        | {"examine": ("h", "examiner-m")})
        self.ledger = Ledger(self.d / "ledger")
        self.gate = Gate(self.d / "gate", deployer=kw.pop("deployer", None))
        return Pipeline(router=router, ledger=self.ledger, llm_for=lambda h, m: self.llm, gate=self.gate,
                        products=self.d / "products", workroot=self.d / "work", checks_store=self.d / "checks", **kw)


class GateTests(Base):
    def test_good_build_passes_and_is_promoted_with_evidence(self):
        class Dep:
            gated = []
            def mark_gated(self, p, v): self.gated.append((p, v))
        dep = Dep()
        out = self.pipe([GOOD], STRONG, deployer=dep).run(MOLD)
        self.assertTrue(out["ok"], out.get("verdict"))
        v = out["verdict"]
        self.assertEqual(v["uncovered_rules"], [])
        self.assertGreaterEqual(v["mutation"]["kill_rate"], 0.7)
        self.assertGreater(v["mutation"]["total"], 5)
        self.assertTrue((self.d / "products/toy-shop/v1/rules.py").exists())
        self.assertTrue((self.d / "gate/toy-shop/1.json").exists())
        self.assertEqual(dep.gated, [("toy-shop", 1)])
        stages = [r["stage"] for r in self.ledger.rows("toy-shop")]
        self.assertEqual(stages, ["analyse", "plan", "examine", "implement", "evaluate"])
        self.assertFalse(v["isolation"]["checks_path_in_builder_workdir"])
        self.assertFalse(v["isolation"]["builder_manifest"]["checks_visible"])

    def test_off_by_one_fails_then_retry_passes_without_leaking_checks(self):
        p = self.pipe([BUGGY, GOOD], STRONG)
        out = p.run(MOLD)
        self.assertTrue(out["ok"])
        self.assertEqual(out["attempts"], 2)
        builder_prompts = [c[1] for c in self.llm.calls if "examiner" not in c[0]]
        self.assertIn("R1", builder_prompts[1])
        self.assertIn("a check failed:", builder_prompts[1])  # kinds of failure only: no case ids, no scenario values
        self.assertIn("qty >= 10", builder_prompts[1])  # the retry patches its own previous code
        import re
        told = re.sub(r"```python.*?```", "", builder_prompts[1], flags=re.S)  # its own code is not a leak
        for secret in ("c-r1-10", "c-r2-11", "c-r2-50", "o1", "quantity"):
            self.assertNotIn(secret, told)
            self.assertNotIn(secret, builder_prompts[0])
        fails = [r for r in self.ledger.rows("toy-shop") if r["stage"] == "evaluate"]
        self.assertEqual([r["outcome"] for r in fails], ["fail", "pass"])

    def test_retries_are_bounded_and_bad_code_never_ships(self):
        out = self.pipe([BUGGY], STRONG, max_attempts=2).run(MOLD)
        self.assertFalse(out["ok"])
        self.assertEqual(out["attempts"], 2)
        self.assertFalse((self.d / "products").exists())

    def test_rule_without_a_check_blocks_release(self):
        few = {"cases": STRONG["cases"][:4]}  # nothing for D-hand-off
        out = self.pipe([GOOD], few).run(MOLD)
        self.assertFalse(out["ok"])
        self.assertIn("D-hand-off", out["verdict"]["uncovered_rules"])

    def test_metric_rule_without_a_check_blocks_release(self):
        mold = Mold("toy-shop", 1, list(MOLD.rules) + [
            Rule("M1", "Most orders finish without a person.", "owner:q3", type="metric")])
        out = self.pipe([GOOD], STRONG).run(mold)
        self.assertFalse(out["ok"])
        self.assertIn("M1", out["verdict"]["uncovered_rules"])

    def test_checks_that_assert_nothing_are_caught_by_mutation(self):
        out = self.pipe([GOOD], NO_BOUNDARY).run(MOLD)
        self.assertFalse(out["ok"])
        self.assertLess(out["verdict"]["mutation"]["critical_kill_rate"], 0.85)
        self.assertTrue(out["verdict"]["mutation"]["survivors"])  # reported, not hidden

    def test_missing_boundary_checks_are_sent_back_to_the_examiner_not_the_builder(self):
        p = self.pipe([GOOD], (NO_BOUNDARY, SHARPER))
        out = p.run(MOLD)
        self.assertTrue(out["ok"], out.get("verdict"))
        self.assertEqual(out["attempts"], 1)  # builder was not asked to retry
        stages = [r["stage"] for r in self.ledger.rows("toy-shop")]
        self.assertEqual(stages.count("implement"), 1)
        self.assertEqual(stages.count("examine"), 2)
        self.assertTrue(out["verdict"]["checks"] > 3)

    def test_money_write_without_idempotency_key_fails(self):
        nokey = GOOD.replace(', "idempotency_key": "reserve:" + oid', "")
        out = self.pipe([nokey], STRONG, max_attempts=1).run(MOLD)
        self.assertFalse(out["ok"])
        self.assertIn("R1", out["verdict"]["failing_rules"])

    def test_double_delivery_must_not_double_write(self):
        twice = GOOD.replace('ctx.effect("reserve:" + oid, lambda: ctx.call(', '(lambda f: f())(lambda: ctx.call(').replace('"idempotency_key": "reserve:" + oid}))', '"idempotency_key": "reserve:" + oid + str(len(ctx.calls))}))')
        out = self.pipe([twice], STRONG, max_attempts=1).run(MOLD)
        self.assertFalse(out["ok"])

    def test_examiner_must_not_be_the_builder_model(self):
        ex = Examiner(FakeLLM(lambda *a: "{}"), "same", self.d / "c")
        with self.assertRaises(ValueError):
            ex.write(MOLD, "same")

    def test_pipeline_refuses_same_model_for_both(self):
        p = self.pipe([GOOD], STRONG)
        p.router.set_route("examine", "h", "builder-m", "oops")
        with self.assertRaises(ValueError):
            p.run(MOLD)


class ScanTests(Base):
    def test_scan_blocks_io_and_legacy_imports(self):
        for bad in ("import os\ndef handle(ctx, req): return {}", "from policy import decide\ndef handle(ctx, req): return {}",
                    "def handle(ctx, req):\n    open('/etc/passwd')", "def handle(ctx, req):\n    return eval('1')",
                    "import requests\ndef handle(ctx, req): return {}", "x = 1"):
            self.assertTrue(scan(bad), bad)
        self.assertEqual(scan(GOOD), [])

    def test_scan_allows_ordinary_classes_but_not_escape_hatches(self):
        ok = "class A:\n    def __init__(self):\n        self.x = 1\ndef handle(ctx, req):\n    return {}"
        self.assertEqual(scan(ok), [])
        self.assertTrue(scan("def handle(ctx, req):\n    return ().__class__.__bases__"))

    def test_impossible_checks_are_dropped_not_enforced(self):
        from harness.examiner import valid_case
        good = STRONG["cases"][0]
        self.assertTrue(valid_case(good, {"shop_get_order", "shop_reserve", "chat_request_approval"}))
        self.assertFalse(valid_case(dict(good, expect={"status": "solved"})))
        self.assertFalse(valid_case(good, {"other_tool"}))  # tools the service does not have

    def test_builder_output_with_banned_import_cannot_pass(self):
        evil = "import os\n" + GOOD
        out = self.pipe([evil], STRONG, max_attempts=1).run(MOLD)
        self.assertFalse(out["ok"])
        self.assertIn("safety scan", out["verdict"]["reasons"][0])

    def test_runner_survives_infinite_loop_and_crash(self):
        loop = self.d / "loop.py"
        loop.write_text("def handle(ctx, req):\n    while True: pass\n")
        chk = self.d / "c.json"
        chk.write_text(json.dumps(STRONG))
        res = run_checks(str(loop), str(chk), 1, timeout=3)
        self.assertTrue(res.get("load_error"))
        boom = self.d / "boom.py"
        boom.write_text("def handle(ctx, req):\n    raise ValueError('x')\n")
        res = run_checks(str(boom), str(chk), 1)
        self.assertTrue(all(not all(c["passes"]) for c in res["cases"]))


class RuntimeSurface(unittest.TestCase):
    def test_real_ctx_matches_fake_ctx_surface_and_dedupes_effects(self):
        from app_template.server import Ctx
        from door import App, Store
        from harness.check_runner import FakeCtx

        class W:
            def __init__(self): self.n = 0
            def set_trace(self, c): pass
            def set_deadline(self, s): pass
            def call(self, tool, args): self.n += 1; return {"ok": True}
        with tempfile.TemporaryDirectory() as d:
            app = App("s", Store(Path(d) / "s.sqlite"), "r")
            w = W()
            app.world = w
            for name in [n for n in dir(FakeCtx) if not n.startswith("_") and callable(getattr(FakeCtx, n))]:
                if name in ("call", "effect", "event_seen", "event_done", "link_approval", "get", "put"):
                    self.assertTrue(callable(getattr(Ctx, name)), name)
            a, b = Ctx(app, "p", 1, []), Ctx(app, "p", 2, [])  # two versions share effects
            r1, f1 = a.effect("k", lambda: a.call("t", {}))
            r2, f2 = b.effect("k", lambda: b.call("t", {}))
            self.assertEqual((f1, f2, w.n), (True, False, 1))
            a.put("x", {"n": 1})
            self.assertEqual(b.get("x"), {"n": 1})
            self.assertIsNone(a.event_seen("e"))
            a.event_done("e", {"status": "handled"})
            self.assertEqual(b.event_seen("e"), {"status": "handled"})


if __name__ == "__main__":
    unittest.main()


class SamplesTests(unittest.TestCase):
    def test_capture_chains_ids_and_skips_writes(self):
        from harness.samples import capture, for_prompt
        calls = []

        class W:
            def call(self, tool, args):
                calls.append(tool)
                if tool == "desk_get_ticket":
                    return {"id": args["ticket_id"], "order_id": "o-7", "text": "hi"}
                if tool == "shop_get_order":
                    return {"id": args["order_id"], "amount": 1800, "lines": [{"id": "l1"}]}
                if tool == "desk_list_tickets":
                    return {"tickets": [{"id": "t-1"}]}
                raise RuntimeError("503")
        schemas = {"desk_list_tickets": {"properties": {}, "required": []},
                   "desk_get_ticket": {"properties": {"ticket_id": {"type": "string"}}, "required": ["ticket_id"]},
                   "shop_get_order": {"properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
                   "shop_refund": {"properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
                   "shop_find_orders": {"properties": {"email": {"type": "string"}}, "required": ["email"]}}
        with tempfile.TemporaryDirectory() as d:
            out = capture(W(), schemas, d)
            self.assertNotIn("shop_refund", calls)  # never calls a write
            self.assertEqual(out["responses"]["shop_get_order"][0]["response"]["amount"], 1800)
            self.assertIn("shop_find_orders", out["not_called"])  # no email was ever seen
            self.assertTrue((Path(d) / "samples.json").exists())
            sp = for_prompt(out, schemas)
            self.assertIn("captured_responses", sp)


class PromptTests(Base):
    def test_both_models_see_the_captured_field_names_even_with_huge_schemas(self):
        from harness.samples import for_prompt
        cap = {"responses": {"shop_get_order": [{"args": {"order_id": "o"}, "response": {"price_paid": 1800, "delivered_at": "x"}}]}}
        big = {f"tool_{i}": {"properties": {f"p{j}": {"type": "string", "description": "d" * 100} for j in range(30)}} for i in range(40)}
        samples = for_prompt(cap, big)
        self.assertEqual(list(samples)[0], "captured_responses")
        p = self.pipe([GOOD], STRONG)
        p.run(MOLD, samples)
        for system, prompt, model in self.llm.calls:
            self.assertIn("price_paid", prompt)
            self.assertIn("delivered_at", prompt)


class FakeWorldTests(unittest.TestCase):
    def test_unscripted_write_succeeds_but_unscripted_read_fails(self):
        from harness.check_runner import FakeCtx, WorldFail
        c = FakeCtx({})
        self.assertTrue(c.call("payments_label", {"idempotency_key": "k"})["ok"])
        with self.assertRaises(WorldFail):
            c.call("payments_get_order", {"order_id": "o"})


class ReviewTests(Base):
    WRONG = case("c-wrong", "R1", 10, {"status": "handled", "no_calls": ["shop_reserve"]})  # contradicts R1

    def _llm(self, verdict):
        def fn(system, prompt, model):
            if "examiner" in system and "FAITHFUL" in prompt:
                return json.dumps({"verdicts": [{"id": "c-wrong", "verdict": verdict, "reason": "R1 says 10 is reserved"}]})
            if "examiner" in system:
                return json.dumps({"cases": STRONG["cases"] + [self.WRONG]})
            return "```python\n" + GOOD + "\n```"
        return FakeLLM(fn)

    def _pipe(self, verdict):
        self.llm = self._llm(verdict)
        router = Router(root=self.d / "ledger", defaults={s: ("h", "builder-m") for s in ("analyse", "plan", "implement", "evaluate")} | {"examine": ("h", "examiner-m")})
        self.ledger = Ledger(self.d / "ledger")
        return Pipeline(router=router, ledger=self.ledger, llm_for=lambda h, m: self.llm, gate=Gate(self.d / "gate"),
                        products=self.d / "products", workroot=self.d / "work", checks_store=self.d / "checks", max_attempts=2)

    def test_wrong_check_is_removed_recorded_and_build_released(self):
        out = self._pipe("wrong").run(MOLD)
        self.assertTrue(out["ok"], out.get("verdict"))
        self.assertEqual([d["id"] for d in out["verdict"]["disputed_checks"]], ["c-wrong"])
        self.assertIn("review", [r["stage"] for r in self.ledger.rows("toy-shop")])
        self.assertEqual(out["verdict"]["uncovered_rules"], [])  # coverage still enforced

    def test_faithful_check_stays_and_build_stays_blocked(self):
        out = self._pipe("faithful").run(MOLD)
        self.assertFalse(out["ok"])
        self.assertFalse((self.d / "products").exists())

    def test_builder_model_is_never_asked_to_review(self):
        self._pipe("wrong").run(MOLD)
        for system, prompt, model in self.llm.calls:
            if "FAITHFUL" in prompt:
                self.assertEqual(model, "examiner-m")


class CheckRunnerSteps(unittest.TestCase):
    def test_steps_run_before_main_delivery_in_same_ctx(self):
        from harness.check_runner import evaluate

        def handle(ctx, req):
            if req["kind"] == "ticket.created":
                ctx.put("plan", "pay")
                return {"status": "deferred", "summary": "x", "rules": []}
            ctx.call("payments_refund", {"idempotency_key": "k"}) if ctx.get("plan") else None
            return {"status": "handled", "summary": "ok", "rules": []}
        case = {"id": "c", "kind": "approval.decided", "payload": {}, "steps": [{"kind": "ticket.created"}],
                "expect": {"status": "handled", "calls": [{"tool": "payments_refund"}]}}
        self.assertEqual(evaluate(handle, case), [])
        case["steps"] = []
        self.assertTrue(evaluate(handle, case))
