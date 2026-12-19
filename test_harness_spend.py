"""The cap for a key that has no limit of its own."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from harness.budget import Budget, BudgetError, BudgetLLM
from harness.llm import FakeLLM


def failing(status):
    def fn(*a):
        if status is None:
            raise requests.Timeout("timed out")
        response = requests.Response()
        response.status_code = status
        raise requests.HTTPError(response=response)
    return FakeLLM(fn)


class StrictSpend(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HARNESS_STRICT_SPEND": "1",
                                                "HARNESS_SPEND_FILE": str(self.d / "total.json")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def budget(self, folder, run):
        return Budget(self.d / folder, run, run_cap=2.5, lifetime_cap=2.5)

    def ask(self, inner, folder="a", run="r1", prompt="p"):
        return BudgetLLM(inner, self.budget(folder, run)).complete("s", prompt, "unlisted", max_tokens=16000)

    def test_timeouts_and_server_errors_count_and_refusals_do_not(self):
        for status, counts in ((429, False), (401, False), (503, True), (None, True)):
            before = self.budget("a", "r1").spent()
            with self.assertRaises(requests.RequestException):
                self.ask(failing(status), prompt=str(status))
            self.assertEqual(self.budget("a", "r1").spent() > before, counts, status)

    def test_one_total_across_folders_and_runs_stops_before_the_cap(self):
        calls = []
        with self.assertRaises(BudgetError):
            for i in range(20):
                try:
                    self.ask(failing(None), folder=f"f{i}", run=f"r{i}", prompt=str(i))
                except requests.Timeout:
                    calls.append(i)
        self.assertEqual(len(calls), 6)  # about $0.40 a call at the assumed price
        self.assertLessEqual(self.budget("z", "z").spent(), 2.5)


if __name__ == "__main__":
    unittest.main()
