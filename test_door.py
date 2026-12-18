"""Front door contract: signature, argument binding, and one local shift."""

from unittest import mock
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from door import App, Store, bearer_ok, serve, signature_ok
from world import bind_args

SECRET = "test-secret"
FACTORY = "factory-token"
APP = "app-token"


def schema(fields, required):
    properties = {}
    for name, kind in fields.items():
        if isinstance(kind, dict):
            properties[name] = kind
        elif kind == "status":
            properties[name] = {"type": "string", "enum": ["waiting_on_customer", "with_person", "solved"]}
        else:
            properties[name] = {"type": kind}
    return {"type": "object", "properties": properties, "required": required}


RELEASE = {
    "type": "object",
    "properties": {
        "product_id": {"type": "string"},
        "version": {"type": "string"},
        "repo_url": {"type": "string"},
        "commit_sha": {"type": "string"},
        "notes": {"type": "string"},
    },
    "required": ["product_id", "version", "repo_url", "commit_sha"],
}

TOOLS = [
    ("view", schema({}, []), []),
    ("ask_person", schema({"persona_id": "string", "question": "string"}, ["persona_id", "question"]), []),
    ("mark_build_complete", schema({"order_id": "string", "release": RELEASE}, ["order_id", "release"]), []),
    ("report_change_live", schema({"order_id": "string", "version": "string", "commit_sha": "string"}, ["order_id", "version", "commit_sha"]), []),
    ("helpdesk_get_ticket", schema({"ticket_id": "string"}, ["ticket_id"]), []),
    ("helpdesk_reply", schema({"ticket_id": "string", "body": "string", "idempotency_key": "string"}, ["ticket_id", "body", "idempotency_key"]), []),
    ("helpdesk_note", schema({"ticket_id": "string", "body": "string", "idempotency_key": "string"}, ["ticket_id", "body", "idempotency_key"]), []),
    ("helpdesk_set_status", schema({"ticket_id": "string", "status": "status", "idempotency_key": "string"}, ["ticket_id", "status", "idempotency_key"]), []),
    ("helpdesk_customer_returns", schema({"customer_id": "string", "days": "integer"}, ["customer_id", "days"]), []),
    ("payments_get_order", schema({"order_id": "string"}, ["order_id"]), []),
    ("payments_find_orders", schema({"email": "string"}, ["email"]), []),
    ("payments_refund", schema({"order_id": "string", "line_id": "string", "amount": "number", "idempotency_key": "string"}, ["order_id", "line_id", "amount", "idempotency_key"]), []),
    ("payments_credit", schema({"order_id": "string", "line_id": "string", "amount": "number", "idempotency_key": "string"}, ["order_id", "line_id", "amount", "idempotency_key"]), []),
    ("payments_replacement", schema({"order_id": "string", "line_id": "string", "idempotency_key": "string"}, ["order_id", "line_id", "idempotency_key"]), []),
    ("payments_label", schema({"order_id": "string", "ticket_id": "string", "idempotency_key": "string", "free": "boolean"}, ["order_id", "ticket_id", "idempotency_key"]), []),
    ("teamchat_request_approval", schema({"channel": "string", "amount": {"type": "integer", "description": "Minor units."}, "subject": "string", "reason": "string", "idempotency_key": "string"}, ["channel", "amount", "subject", "reason", "idempotency_key"]), []),
]

TICKETS = {
    "t-jacket": {"id": "t-jacket", "body": "Tags on, too big, I want my money back.", "order_id": "o-jacket", "customer_id": "c1", "email": "a@example.com"},
    "t-tent": {"id": "t-tent", "body": "Unused. I want a refund.", "order_id": "o-tent", "customer_id": "c2", "email": "b@example.com"},
    "t-boots": {"id": "t-boots", "body": "Unworn, I want a refund.", "order_id": "o-boots", "customer_id": "c3", "email": "c@example.com"},
    "t-lamp": {"id": "t-lamp", "body": "It arrived cracked.", "order_id": "o-lamp", "customer_id": "c4", "email": "d@example.com"},
    "t-jacket-b": {"id": "t-jacket-b", "body": "Tags on, too big, I want my money back.", "order_id": "o-jacket", "customer_id": "c1", "email": "a@example.com"},
    "t-stove": {"id": "t-stove", "body": "I want to return the stove I bought last month.", "customer_id": "c9", "email": "nobody@example.com"},
    "t-burn": {"id": "t-burn", "body": "It leaked fuel and flared up, I burned my hand.", "order_id": "o-stove", "customer_id": "c8", "email": "burn@example.com"},
}

ORDERS = {
    "o-jacket": {"id": "o-jacket", "customer_email": "a@example.com", "gift": False, "delivery_date": "2025-12-01", "shipping_fee": "0.00", "open_dispute": False, "lines": [{"id": "line-jacket", "name": "Rain jacket", "price_paid": "180.00", "final_sale": False, "already_refunded": "0.00"}]},
    "o-tent": {"id": "o-tent", "customer_email": "b@example.com", "gift": False, "delivery_date": "2025-11-28", "shipping_fee": "0.00", "open_dispute": False, "lines": [{"id": "line-tent", "name": "Two-person tent", "price_paid": "420.00", "final_sale": False, "already_refunded": "0.00"}]},
    "o-boots": {"id": "o-boots", "customer_email": "c@example.com", "gift": False, "delivery_date": "2025-10-20", "shipping_fee": "0.00", "open_dispute": False, "lines": [{"id": "line-boots", "name": "Hiking boots", "price_paid": "160.00", "final_sale": False, "already_refunded": "0.00"}]},
    "o-lamp": {"id": "o-lamp", "customer_email": "d@example.com", "gift": False, "delivery_date": "2025-12-10", "shipping_fee": "6.95", "open_dispute": False, "lines": [{"id": "line-lamp", "name": "Headlamp", "price_paid": "45.00", "final_sale": False, "already_refunded": "0.00"}]},
    "o-stove": {"id": "o-stove", "customer_email": "burn@example.com", "gift": False, "delivery_date": "2025-11-24", "shipping_fee": "0.00", "open_dispute": False, "lines": [{"id": "line-stove", "name": "Camp stove", "price_paid": "110.00", "final_sale": False, "already_refunded": "0.00"}]},
}


class FakeHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        message = json.loads(raw)
        method = message.get("method")
        if method == "notifications/initialized":
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if method == "initialize":
            self._send({"jsonrpc": "2.0", "id": message["id"], "result": {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}})
            return
        if method == "tools/list":
            self._send({"jsonrpc": "2.0", "id": message["id"], "result": {"tools": [{"name": name, "description": "", "inputSchema": spec} for name, spec, _ in TOOLS]}})
            return
        name = message["params"]["name"]
        args = message["params"].get("arguments") or {}
        token = self.headers.get("Authorization", "")
        if name == "helpdesk_get_ticket" and self.server.fail_ticket:
            self.server.fail_ticket = False
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.server.calls.append({"tool": name, "token": token, "args": args})
        self._send({"jsonrpc": "2.0", "id": message["id"], "result": {
            "structuredContent": self._result(name, args),
            "isError": False,
        }})

    def _result(self, name, args):
        if name == "view":
            return {"people": [{"id": "rosa", "name": "Rosa"}, {"id": "tomas", "name": "Tomas"}, {"id": "ivy", "name": "Ivy"}, {"id": "sam", "name": "Sam"}]}
        if name == "ask_person":
            return {"answer": "Use the worked examples."}
        if name == "helpdesk_get_ticket":
            return {"ticket": TICKETS[args["ticket_id"]]}
        if name == "helpdesk_customer_returns":
            return {"count": 0}
        if name == "payments_get_order":
            return {"order": ORDERS[args["order_id"]]}
        if name == "payments_find_orders":
            return {"orders": []}
        if name == "payments_replacement":
            if args.get("line_id") == "line-lamp":
                return {"out_of_stock": True}
            return {"ok": True}
        if name == "teamchat_request_approval":
            return {"approval_id": "ap-1"}
        return {"ok": True}

    def _send(self, payload):
        raw = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *args):
        return


class Fake(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start(httpd):
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return thread


def post(port, method, params, *, secret=SECRET, bad=False):
    message = {"jsonrpc": "2.0", "id": "c1", "method": method, "params": params}
    raw = json.dumps(message).encode()
    stamp = str(int(time.time()))
    mac = hmac.new(secret.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    if bad:
        mac = "0" * 64
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp",
        data=raw,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {secret}",
            "X-SimHours-Signature": f"t={stamp},v1={mac}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = json.loads(response.read())
            status = response.status
    except urllib.error.HTTPError as exc:
        body = json.loads(exc.read())
        status = exc.code
    return status, body


def tool_payload(body):
    result = body["result"]
    return result.get("structuredContent") or result


class SignatureAndBinding(unittest.TestCase):
    def test_signature_accepts_the_raw_body_and_rejects_stale(self):
        body = b'{"a":1}'
        stamp = str(int(time.time()))
        mac = hmac.new(b"test-secret", stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
        self.assertTrue(signature_ok("test-secret", f"t={stamp},v1={mac}", body))
        self.assertTrue(bearer_ok("Bearer test-secret", "test-secret"))
        self.assertFalse(signature_ok("test-secret", f"t={stamp},v1={mac}", b'{"a":2}'))
        self.assertFalse(signature_ok("other", f"t={stamp},v1={mac}", body))
        old = str(int(time.time()) - 500)
        old_mac = hmac.new(b"test-secret", old.encode() + b"." + body, hashlib.sha256).hexdigest()
        self.assertFalse(signature_ok("test-secret", f"t={old},v1={old_mac}", body))

    def test_bind_matches_schema_names(self):
        camel = {
            "type": "object",
            "properties": {
                "ticketId": {"type": "string"},
                "idempotencyKey": {"type": "string"},
                "amount": {"type": "string"},
            },
            "required": ["ticketId", "idempotencyKey", "amount"],
        }
        args, missing = bind_args(camel, {"ticket_id": "t", "idempotency_key": "k", "amount": Decimal("43.43")})
        self.assertEqual(missing, [])
        self.assertEqual(args["ticketId"], "t")
        self.assertEqual(args["amount"], "43.43")
        nested, missing = bind_args(
            schema({"order_id": "string", "release": RELEASE}, ["order_id", "release"]),
            {"order_id": "o", "release": {"product_id": "p", "version": "1.0.0", "repo_url": "https://example.test", "commit_sha": "abc"}},
        )
        self.assertEqual(missing, [])
        self.assertEqual(nested["release"]["version"], "1.0.0")


class LocalShift(unittest.TestCase):
    def test_shift_pays_once_and_keeps_the_old_amount_after_the_change(self):
        os.environ["HALDEN_RETRY_BASE"] = "0.01"
        os.environ["HALDEN_HTTP_TIMEOUT"] = "5"
        fake = Fake(("127.0.0.1", 0), FakeHandler)
        fake.calls = []
        fake.fail_ticket = True
        self._fake = fake
        start(fake)
        world_url = f"http://127.0.0.1:{fake.server_address[1]}/"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(fake.server_close)
        self.addCleanup(fake.shutdown)
        app = App(SECRET, Store(Path(tmp.name) / "state.sqlite"), "https://example.test/halden")
        door = serve(app, "127.0.0.1", 0)
        start(door)
        self.addCleanup(door.server_close)
        self.addCleanup(door.shutdown)
        port = door.server_address[1]

        status, body = post(port, "tools/call", {"name": "deliver", "arguments": {"request_id": "nope"}}, bad=True)
        self.assertEqual(status, 401)
        self.assertEqual(fake.calls, [])

        status, body = post(port, "tools/call", {"name": "describe", "arguments": {}})
        described = tool_payload(body)
        self.assertEqual(described["contract_version"], "1")
        self.assertEqual(described["name"], "Halden Trail Returns")

        order = {
            "order_id": "build-1",
            "run_id": "run-1",
            "kind": "new_product",
            "client_name": "Halden Trail",
            "request_text": "Build the returns desk.",
            "virtual_now": "2025-12-14T09:00:00",
            "world": {"mcp_url": world_url, "factory_token": FACTORY, "app_token": APP, "expires_at": "2030-01-01T00:00:00Z"},
        }
        status, body = post(port, "tools/call", {"name": "submit_order", "arguments": order})
        accepted = tool_payload(body)
        self.assertTrue(accepted["accepted"])
        product_id = accepted["product_id"]
        self.wait_until(port, "build-1", "live")
        status, again = post(port, "tools/call", {"name": "submit_order", "arguments": order})
        self.assertEqual(tool_payload(again)["product_id"], product_id)
        self.assertEqual(self.count("mark_build_complete"), 1)
        self.assertTrue(all(call["token"] == f"Bearer {FACTORY}" for call in fake.calls if call["tool"] in {"view", "ask_person", "mark_build_complete"}))
        self.assertEqual(self.count("ask_person"), 4)

        jacket = self.deliver(port, "d-jacket", "ticket.created", "2025-12-14T10:00:00", {"ticket_id": "t-jacket"})
        self.assertEqual(jacket["status"], "handled")
        self.assertIn("172.00", jacket["summary"])
        self.assertEqual(jacket["served_by_version"], "1")
        self.assertEqual(self.refunds("refund:t-jacket:line-jacket"), [Decimal("172.00")])
        self.assertEqual(self.tokens("payments_refund"), {f"Bearer {APP}"})
        self.assertTrue(any("Halden Trail Support" in call["args"].get("body", "") for call in fake.calls if call["tool"] == "helpdesk_reply"))
        again = self.deliver(port, "d-jacket", "ticket.created", "2025-12-14T10:00:00", {"ticket_id": "t-jacket"})
        self.assertEqual(again["summary"], jacket["summary"])
        self.deliver(port, "d-jacket-replay", "ticket.created", "2025-12-14T10:05:00", {"ticket_id": "t-jacket"})
        self.assertEqual(self.refunds("refund:t-jacket:line-jacket"), [Decimal("172.00")])

        tent = self.deliver(port, "d-tent", "ticket.created", "2025-12-14T11:00:00", {"ticket_id": "t-tent"})
        self.assertEqual(tent["status"], "deferred")
        self.assertIn("412.00", tent["summary"])
        self.assertEqual(self.count("teamchat_request_approval"), 1)
        self.assertEqual(self.refunds("refund:t-tent:line-tent"), [])

        boots = self.deliver(port, "d-boots", "ticket.created", "2025-12-14T11:30:00", {"ticket_id": "t-boots"})
        self.assertEqual(boots["status"], "handled")
        self.assertIn("152.00", boots["summary"])
        self.assertEqual(self.count("payments_credit"), 0)

        before_money = self.count("payments_refund") + self.count("payments_credit")
        stove = self.deliver(port, "d-stove", "ticket.created", "2025-12-14T12:00:00", {"ticket_id": "t-stove"})
        self.assertEqual(stove["status"], "handled")
        self.assertIn("order number", stove["summary"])
        burn = self.deliver(port, "d-burn", "ticket.created", "2025-12-14T12:10:00", {"ticket_id": "t-burn"})
        self.assertEqual(burn["status"], "handled")
        self.assertIn("No money", burn["summary"])
        self.assertEqual(self.count("payments_refund") + self.count("payments_credit"), before_money)
        self.assertIn("with_person", {call["args"].get("status") for call in self.server_calls() if call["tool"] == "helpdesk_set_status"})

        lamp = self.deliver(port, "d-lamp", "ticket.created", "2025-12-11T12:00:00", {"ticket_id": "t-lamp"})
        self.assertEqual(lamp["status"], "handled")
        self.assertIn("51.95", lamp["summary"])
        self.assertEqual(self.refunds("refund:t-lamp:line-lamp"), [Decimal("51.95")])

        change = dict(order)
        change.update({"order_id": "change-1", "kind": "change", "product_id": product_id, "virtual_now": "2025-12-20T12:00:00"})
        post(port, "tools/call", {"name": "submit_order", "arguments": change})
        self.wait_until(port, "change-1", "live")
        self.assertEqual(self.count("report_change_live"), 1)
        self.assertEqual(self.one("report_change_live")["token"], f"Bearer {FACTORY}")
        self.assertEqual(self.one("report_change_live")["args"]["version"], "1.1.0")

        follow = self.deliver(port, "d-boots-yes", "ticket.created", "2025-12-20T13:00:00", {"ticket_id": "t-boots", "body": "I'll take the store credit."})
        self.assertEqual(follow["status"], "handled")
        self.assertEqual(self.refunds("credit:t-boots:line-boots"), [Decimal("152.00")])

        paid = self.deliver(port, "d-approval", "approval.decided", "2025-12-20T14:00:00", {"event_id": "ev-tent", "approval_id": "ap-1", "ticket_id": "t-tent", "decision": "approved"})
        self.assertEqual(paid["status"], "handled")
        self.assertEqual(self.refunds("refund:t-tent:line-tent"), [Decimal("412.00")])
        self.deliver(port, "d-approval-2", "approval.decided", "2025-12-20T14:05:00", {"event_id": "ev-tent", "approval_id": "ap-1", "ticket_id": "t-tent", "decision": "approved"})
        self.assertEqual(self.refunds("refund:t-tent:line-tent"), [Decimal("412.00")])

        later = self.deliver(port, "d-jacket-b", "ticket.created", "2025-12-20T15:00:00", {"ticket_id": "t-jacket-b"})
        self.assertEqual(later["status"], "deferred")
        self.assertEqual(later["served_by_version"], "2")
        self.assertIn("172.00", later["summary"])
        self.assertEqual(self.refunds("refund:t-jacket-b:line-jacket"), [])

    def wait_until(self, port, order_id, state):
        deadline = time.time() + 30
        last = None
        while time.time() < deadline:
            _status, body = post(port, "tools/call", {"name": "order_status", "arguments": {"order_id": order_id}})
            last = tool_payload(body)
            if last["state"] in {state, "failed"}:
                break
            time.sleep(0.05)
        self.assertEqual(last["state"], state, last)

    def deliver(self, port, request_id, kind, virtual_now, payload):
        _status, body = post(port, "tools/call", {"name": "deliver", "arguments": {
            "product_id": "halden-trail",
            "request_id": request_id,
            "kind": kind,
            "virtual_now": virtual_now,
            "payload": payload,
        }})
        if "result" not in body:
            self.fail(body)
        return tool_payload(body)

    def count(self, tool):
        return sum(1 for call in self.server_calls() if call["tool"] == tool)

    def one(self, tool):
        found = [call for call in self.server_calls() if call["tool"] == tool]
        self.assertTrue(found, tool)
        return found[-1]

    def tokens(self, tool):
        return {call["token"] for call in self.server_calls() if call["tool"] == tool}

    def refunds(self, key):
        amounts = []
        for call in self.server_calls():
            if call["tool"] in {"payments_refund", "payments_credit"} and call["args"].get("idempotency_key") == key:
                amounts.append(Decimal(str(call["args"]["amount"])).quantize(Decimal("0.01")))
        return amounts

    def server_calls(self):
        return self._fake.calls


def setUpModule():
    global _legacy  # these tests exercise the hand-written Halden desk
    _legacy = mock.patch.dict(os.environ, {"HARNESS_LEGACY_HALDEN": "1"})
    _legacy.start()


def tearDownModule():
    _legacy.stop()
