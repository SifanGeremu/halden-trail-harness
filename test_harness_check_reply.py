"""An unscripted write in a check answers in the live service's shape."""
import unittest

from harness.check_runner import FakeCtx


class UnscriptedWrite(unittest.TestCase):
    def test_reads_as_a_success(self):
        reply = FakeCtx({}).call("teamchat_post", {"text": "hi", "idempotency_key": "k"})
        self.assertEqual((reply["ok"], reply["data"]["status"]), (True, "ok"))

    def test_an_approval_request_answers_with_its_id(self):
        reply = FakeCtx({}).call("teamchat_request_approval", {"channel": "c", "idempotency_key": "k"})
        self.assertTrue(reply["data"]["response"]["approval_id"])


if __name__ == "__main__":
    unittest.main()
