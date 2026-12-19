"""Capture keeps only real records; lookups that show none get one declared shape."""
import json
import os
import tempfile
import unittest

from harness.samples import IN_TEXT, capture, declare


def envelope(tool, response, status="ok"):
    return {"ok": True, "data": {"status": status, "response": response, "tool": tool}}


class World:
    def call(self, tool, args):
        if tool == "policy_list":
            return envelope(tool, {"pages": []})
        return envelope(tool, {"error": "order_unknown"}, "error")


os.environ["HARNESS_LIVE_RECORDS"] = os.devnull  # ignore records saved by real runs on this machine

SCHEMAS = {"policy_list": {}, "orders_get": {"properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}}


class Samples(unittest.TestCase):
    def test_version_strings_are_not_emails(self):
        self.assertEqual(IN_TEXT.findall("software/orders@1.0.0 for a@b.ie"), ["a@b.ie"])

    def test_lookup_never_called_for_lack_of_ids_is_declared_too(self):
        with tempfile.TemporaryDirectory() as d:
            got = capture(World(), SCHEMAS, d, hints={"text": "software/orders@1.0.0"})
            self.assertEqual(got["not_called"], ["orders_get"])
            got = declare(lambda p, s: json.dumps({"orders_get": {"total": 100}}), SCHEMAS, {}, got, d)
        self.assertEqual(got["declared"], ["orders_get"])

    def test_unknown_record_is_not_a_shape_and_gets_declared(self):
        with tempfile.TemporaryDirectory() as d:
            got = capture(World(), SCHEMAS, d, hints={"text": "order AB-1"})
            self.assertNotIn("orders_get", got["responses"])
            got = declare(lambda p, s: json.dumps({"orders_get": {"total": 100}}), SCHEMAS, {}, got, d)
        record = got["responses"]["orders_get"][0]["response"]["data"]
        self.assertEqual((record["status"], record["response"], got["declared"]), ("ok", {"total": 100}, ["orders_get"]))


if __name__ == "__main__":
    unittest.main()
