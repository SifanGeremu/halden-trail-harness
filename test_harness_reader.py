"""A dropped line while reading a message is asked again; other faults are not."""
import unittest
from unittest import mock

import requests

from harness import reader
from harness.budget import BudgetError
from harness.llm import FakeLLM

SCHEMA = {"spoiled": "boolean"}


def failing(*faults):
    left = list(faults)

    def answer(system, prompt, model):
        if left:
            raise left.pop(0)
        return '{"spoiled": true}'
    return FakeLLM(answer)


@mock.patch.object(reader, "RETRY_PAUSES", (0, 0))
class ReaderRetry(unittest.TestCase):
    def test_dropped_line_is_asked_again(self):
        llm = failing(requests.ConnectionError("reset"))
        self.assertEqual(reader.read(llm, "m", "text", SCHEMA), {"spoiled": True})
        self.assertEqual(len(llm.calls), 2)

    def test_gives_up_after_three_tries(self):
        llm = failing(*[requests.ConnectionError("reset")] * 3)
        with self.assertRaises(requests.ConnectionError):
            reader.read(llm, "m", "text", SCHEMA)
        self.assertEqual(len(llm.calls), 3)

    def test_spending_cap_is_not_retried(self):
        llm = failing(BudgetError("cap"))
        with self.assertRaises(BudgetError):
            reader.read(llm, "m", "text", SCHEMA)
        self.assertEqual(len(llm.calls), 1)


if __name__ == "__main__":
    unittest.main()
