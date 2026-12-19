"""Starting ids from what the client said, local time in generated code, decisions under any event name."""
import tempfile
import unittest
from pathlib import Path

from door import App, Store, _handle_relay_webhook
from harness.builder import scan
from harness.faults import MemWorld
from harness.samples import capture
from world import WorldError


def S(*names):
    return {"type": "object", "properties": {n: {"type": "string"} for n in names}, "required": list(names)}


class StartingIds(unittest.TestCase):
    def test_an_id_quoted_in_prose_unlocks_the_rest(self):
        def ticket(args):
            if args["ticket_id"] != "TK-7":
                raise WorldError("not_found", retryable=False)
            return {"ticket_id": "TK-7", "customer": "C-3"}
        world = MemWorld({"helpdesk_get_ticket": ticket, "orders_search": {"order_ids": ["O-9"]},
                          "orders_get": {"order_id": "O-9", "total": 5}})
        world.schemas = {"helpdesk_get_ticket": S("ticket_id"), "orders_search": S("customer"),
                         "orders_get": S("order_id")}
        with tempfile.TemporaryDirectory() as d:
            got = capture(world, world.schemas, d, hints={"qa": [{"answer": "Look at SUB-2 and TK-7."}]})
        self.assertEqual(got["not_called"], [])
        self.assertEqual(got["responses"]["orders_get"][0]["args"], {"order_id": "O-9"})


class LocalTime(unittest.TestCase):
    def test_generated_code_may_use_time_zones(self):
        self.assertEqual(scan("from zoneinfo import ZoneInfo\ndef handle(ctx, req):\n    return {}\n"), [])


class Decisions(unittest.TestCase):
    def test_a_decision_is_recognised_under_any_name(self):
        with tempfile.TemporaryDirectory() as d:
            app = App("s", Store(Path(d) / "s.sqlite"), "r")
            seen = []

            def work(app, args, calls):
                seen.append((args["kind"], args["request_id"]))
                return {"request_id": args["request_id"], "status": "handled",
                        "served_by_version": "1", "summary": ""}, {}
            app.dispatch = work
            data = {"approval_id": "A1", "decision": "approved"}
            for name, wid in (("teamchat.decided", "w1"), ("approval.decided", "w2")):
                _handle_relay_webhook(app, {"type": name, "data": data, "webhook_id": wid})
            self.assertEqual(seen, [("approval.decided", "whook:approval:A1")])


if __name__ == "__main__":
    unittest.main()
