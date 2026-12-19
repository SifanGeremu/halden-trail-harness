"""Checks must answer the records an app reads, or every correct build fails them."""
import unittest

from harness.check_runner import evaluate
from harness.examiner import unanswered, with_empty_listings
from harness.gate import failure_kinds

SCHEMAS = {"desk_get_ticket": {"type": "object", "properties": {"ticket_id": {"type": "string"}}, "required": ["ticket_id"]},
           "desk_search": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}
CASE = {"id": "c", "rule": "R1", "kind": "ticket.created", "payload": {"ticket_id": "t1"}, "expect": {"status": "handled"}}


class Lookups(unittest.TestCase):
    def test_a_case_without_the_record_in_its_payload_is_refused(self):
        self.assertEqual(unanswered(CASE, SCHEMAS), ["desk_get_ticket"])
        self.assertEqual(unanswered(dict(CASE, world={"desk_get_ticket": {"ticket_id": "t1"}}), SCHEMAS), [])

    def test_an_unmentioned_search_finds_nothing(self):
        captured = {"desk_search": [{"args": {"query": "a"}, "response": {"ticket_ids": ["t9"]}}]}
        self.assertEqual(with_empty_listings(CASE, captured)["world"], {"desk_search": {"ticket_ids": []}})
        scripted = dict(CASE, world={"desk_search": {"ticket_ids": ["t2"]}})
        self.assertEqual(with_empty_listings(scripted, captured)["world"], scripted["world"])

    def test_the_builder_is_told_a_lookup_went_unanswered(self):
        def handle(ctx, req):
            try:
                ctx.call("desk_get_ticket", req["payload"])
            except Exception:
                return {"status": "deferred"}
            return {"status": "handled"}

        failures = evaluate(handle, CASE, SCHEMAS)
        self.assertIn("unanswered read desk_get_ticket", failures)
        kinds = failure_kinds([{"rule": "R1", "failures": failures}])["R1"]
        self.assertIn("the code looked up something this case does not provide: desk_get_ticket", kinds)


if __name__ == "__main__":
    unittest.main()
