"""A repeat under a new id changes nothing; the gateway picks matching addresses; building cannot starve serving."""
import tempfile
import unittest
from pathlib import Path

from app_template.server import Ctx
from door import App, Store, tool_deliver
from harness.budget import Budget, BudgetError
from harness.faults import MemWorld
from harness.llm import HTTPLLM, OpenAILLM, from_env
from harness.safety import write_fingerprint

SCHEMA = {"type": "object", "properties": {k: {} for k in ("order_id", "amount", "reason", "idempotency_key", "text")}}


class Repeats(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = App("s", Store(Path(self.tmp.name) / "s.sqlite"), "r")
        self.world = MemWorld()
        self.world.schemas = {"payments_refund": SCHEMA, "helpdesk_reply": SCHEMA}
        self.app.world = self.world

    def call(self, subject, tool="payments_refund", **args):
        Ctx(self.app, "p", 1, [], subject=subject).call(tool, args)

    def test_request_keyed_code_cannot_pay_twice(self):
        for rid in ("r1", "r2"):
            self.call("ticket_id:T1", order_id="o", amount=500, reason=rid, idempotency_key=f"refund:{rid}")
        self.assertEqual(len(self.world.writes("payments_refund")), 1)

    def test_different_work_still_happens(self):
        self.call("ticket_id:T1", order_id="o", amount=500, idempotency_key="a")
        self.call("ticket_id:T2", order_id="o", amount=500, idempotency_key="b")
        self.call("ticket_id:T1", order_id="o", amount=700, idempotency_key="c")
        self.call("ticket_id:T1", "helpdesk_reply", text="one", idempotency_key="d")
        self.call("ticket_id:T1", "helpdesk_reply", text="two", idempotency_key="e")
        self.assertEqual(len(self.world.writes()), 5)

    def test_approvals_for_different_things_are_different(self):
        args = {"amount": 500, "subject": "O-1", "idempotency_key": "a"}
        self.assertNotEqual(write_fingerprint("teamchat_request_approval", args, "s"),
                            write_fingerprint("teamchat_request_approval", dict(args, subject="O-2"), "s"))

    def test_resent_delivery_gets_the_first_answer(self):
        served = []

        def work(app, args, calls):
            served.append(args["request_id"])
            out = {"request_id": args["request_id"], "status": "handled", "served_by_version": "1", "summary": "s"}
            return out, {}
        self.app.dispatch = work

        def send(rid, kind, ticket="T1"):
            return tool_deliver(self.app, {"request_id": rid, "product_id": "p", "kind": kind,
                                           "payload": {"ticket_id": ticket}})
        self.assertEqual(send("a", "ticket.created")["request_id"], "a")
        self.assertEqual(send("b", "ticket.created")["request_id"], "b")
        send("c", "ticket.created", "T2")
        send("d", "ticket.replied")
        send("e", "ticket.replied")
        self.assertEqual(served, ["a", "c", "d", "e"])
        for rid, payload in (("f", {"job": "daily"}), ("g", {"job": "daily"}),
                             ("h", {"job": "report", "week": "W1"}), ("i", {"job": "report", "week": "W1"})):
            tool_deliver(self.app, {"request_id": rid, "product_id": "p", "kind": "schedule.x", "payload": payload})
        self.assertEqual(served[4:], ["f", "g", "h"])


class ModelAndBudget(unittest.TestCase):
    def test_each_gateway_address_gets_its_own_shape(self):
        both = from_env({"api_key": "k", "openai_base_url": "https://g/o", "anthropic_base_url": "https://g/a"})
        self.assertEqual((type(both), both.base), (HTTPLLM, "https://g/a"))
        only = from_env({"api_key": "k", "openai_base_url": "https://g/o"})
        self.assertEqual((type(only), only.base), (OpenAILLM, "https://g/o"))

    def test_building_leaves_a_reserve_for_the_shift(self):
        with tempfile.TemporaryDirectory() as d:
            budget = Budget(d, "r", run_cap=4.0, lifetime_cap=100)
            with self.assertRaises(BudgetError):
                budget.reserve(3.5)
            budget.reserve(3.5, serving=True)


if __name__ == "__main__":
    unittest.main()
