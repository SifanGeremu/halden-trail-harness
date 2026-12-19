"""P3: versioned runtime, deploy, traffic routing, router. Real subprocesses, real HTTP."""
from unittest import mock
import os
import hashlib
import hmac
import json
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from door import App, Store, serve, tool_deliver
from harness.deploy import DeployError, Deployer
from harness.ledger import Ledger
from harness.router import Router
from harness.traffic import Traffic, attach

REF = Path(__file__).parent / "app_template" / "reference" / "halden"
V1, V2 = str(REF / "v1" / "rules.py"), str(REF / "v2" / "rules.py")
SECRET = "s3cret"


def ticket(rid, tid, text="Tags on, too big, I want a refund."):
    return {"request_id": rid, "product_id": "halden-trail", "kind": "ticket.created",
            "virtual_now": "2026-12-14T09:00:00Z", "payload": {"ticket_id": tid, "text": text}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state = self.dir / "state.sqlite"
        self.store = Store(self.state)
        self.app = App(SECRET, self.store, "repo")
        self.tr = attach(self.app, self.store, "halden-trail", {1: V1, 2: V2}, self.state, out_dir=self.dir / "deliveries")
        self.dep = self.tr.deployer

    def tearDown(self):
        self.dep.stop_all()
        self.tmp.cleanup()

    def deliver(self, args):
        return tool_deliver(self.app, args)

    def rows(self):
        out = []
        for f in (self.dir / "deliveries").glob("*.jsonl"):
            out += [json.loads(l) for l in f.read_text().splitlines()]
        return out


class RuntimeAndRouting(Base):
    def test_v1_live_and_served_by_version(self):
        self.assertEqual(self.dep.live("halden-trail"), 1)
        res = self.deliver(ticket("r1", "t1"))
        self.assertEqual(res["served_by_version"], "1")
        self.assertEqual(res["request_id"], "r1")

    def test_version_endpoint_rejects_missing_token(self):
        url, _tok = self.dep.endpoint("halden-trail", 1)
        req = urllib.request.Request(url + "/deliver", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=3)
        self.assertEqual(cm.exception.code, 401)

    def test_same_request_id_answered_once(self):
        a = self.deliver(ticket("dup", "t2"))
        b = self.deliver(ticket("dup", "t2"))
        self.assertEqual(a, b)
        self.assertEqual(len([r for r in self.rows() if r["request_id"] == "dup"]), 1)

    def test_every_delivery_attributed(self):
        for i in range(5):
            self.deliver(ticket(f"a{i}", f"ta{i}"))
        self.deliver({"request_id": "s1", "kind": "schedule.daily", "virtual_now": "2026-12-14T09:00:00Z", "payload": {}})
        rows = self.rows()
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(r["served_by_version"] == 1 and r["pinned_version"] in (1, None) for r in rows))
        self.assertTrue(all(r["request_id"] and r["status"] and r["run_id"] for r in rows))

    def test_switch_keeps_pinned_ticket_on_old_version(self):
        self.deliver(ticket("p1", "tp"))
        self.dep.start("halden-trail", 2)
        self.dep.switch("halden-trail", 2)
        again = self.deliver(ticket("p1-resent", "tp"))
        self.assertEqual(again["served_by_version"], "1")
        fresh = self.deliver(ticket("p2", "tnew"))
        self.assertEqual(fresh["served_by_version"], "2")
        self.assertEqual(self.dep.live("halden-trail"), 2)
        self.assertEqual({v["version"]: v["state"] for v in self.dep.versions("halden-trail")}, {1: "draining", 2: "live"})

    def test_approval_follows_ticket_pin(self):
        self.deliver(ticket("q1", "tq"))
        self.dep.start("halden-trail", 2)
        self.dep.switch("halden-trail", 2)
        v, tid, was = self.tr.route("approval.decided", {"ticket_id": "tq", "decision": "approved"})
        self.assertEqual((v, tid, was), (1, "tq", True))
        v, _t, _w = self.tr.route("approval.decided", {"approval_id": "unknown"})
        self.assertEqual(v, 2)  # unmatched events go to live

    def test_approval_never_pins(self):
        self.tr.route("approval.decided", {"ticket_id": "tz"})
        self.assertIsNone(self.tr.pinned("tz"))

    def test_concurrent_pin_first_writer_wins(self):
        got = []
        def go(v):
            got.append(self.tr.pin("race", v))
        ts = [threading.Thread(target=go, args=(v,)) for v in (1, 2, 1, 2, 1, 2)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(len(set(got)), 1)


class Switching(Base):
    def test_unhealthy_new_version_keeps_traffic_on_old(self):
        self.dep.register("halden-trail", 3, str(self.dir / "missing_rules.py"))
        with self.assertRaises(DeployError):
            self.dep.start("halden-trail", 3)
        with self.assertRaises(DeployError):
            self.dep.switch("halden-trail", 3)
        self.assertEqual(self.dep.live("halden-trail"), 1)
        self.assertEqual(self.deliver(ticket("u1", "tu"))["served_by_version"], "1")

    def test_switch_requires_gate_when_enabled(self):
        self.dep.require_gate = True
        self.dep.start("halden-trail", 2)
        with self.assertRaises(DeployError):
            self.dep.switch("halden-trail", 2)
        self.dep.mark_gated("halden-trail", 2)
        self.dep.switch("halden-trail", 2)
        self.assertEqual(self.dep.live("halden-trail"), 2)

    def test_no_delivery_dropped_during_switch(self):
        self.dep.start("halden-trail", 2)
        results, errors = {}, []
        def go(i):
            try:
                results[i] = self.deliver(ticket(f"c{i}", f"tc{i}"))
            except Exception as exc:
                errors.append(exc)
        ts = []
        for i in range(40):
            t = threading.Thread(target=go, args=(i,))
            ts.append(t); t.start()
            if i == 15:
                self.dep.switch("halden-trail", 2)
        [t.join() for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 40)
        self.assertTrue(all(r["served_by_version"] in ("1", "2") for r in results.values()))
        self.assertEqual(len(self.rows()), 40)
        self.assertIn("2", {r["served_by_version"] for r in results.values()})

    def test_install_v2_hook_switches_runtime(self):
        from datetime import datetime
        self.app.switcher = lambda n: (self.dep.start("halden-trail", n), self.dep.switch("halden-trail", n))
        self.app.install_v2(datetime(2026, 12, 15, 12, 0))
        self.assertEqual(self.dep.live("halden-trail"), 2)
        self.assertEqual(self.app.live_version, 2)


class Failures(Base):
    def test_dead_version_is_restarted(self):
        self.dep.procs[("halden-trail", 1)].kill()
        self.dep.procs[("halden-trail", 1)].wait()
        res = self.deliver(ticket("k1", "tk"))
        self.assertEqual(res["served_by_version"], "1")
        self.assertTrue(self.dep.healthy("halden-trail", 1))

    def test_pinned_version_that_cannot_return_falls_back_to_live(self):
        self.deliver(ticket("f1", "tf"))
        self.dep.start("halden-trail", 2)
        self.dep.switch("halden-trail", 2)
        self.dep.stop("halden-trail", 1)
        res = self.deliver(ticket("f2", "tf"))
        self.assertEqual(res["served_by_version"], "2")
        row = [r for r in self.rows() if r["request_id"] == "f2"][0]
        self.assertTrue(row["fallback"])
        self.assertEqual(row["pinned_version"], 1)

    def test_failed_delivery_can_be_retried_with_same_id(self):
        self.dep.stop("halden-trail", 1)
        self.dep.stop("halden-trail", 1)
        self.dep._set("halden-trail", 1, state="live")
        self.dep.register("halden-trail", 1, str(self.dir / "gone.py"))
        with self.assertRaises(Exception):
            self.deliver(ticket("x1", "tx"))
        self.dep.register("halden-trail", 1, V1)
        res = self.deliver(ticket("x1", "tx"))  # claim was abandoned, so this runs fresh
        self.assertEqual(res["served_by_version"], "1")

    def test_recover_adopts_running_versions_after_door_restart(self):
        d2 = Deployer(self.store, self.state)
        d2.recover("halden-trail")
        self.assertEqual(d2.live("halden-trail"), 1)
        self.assertTrue(d2.healthy("halden-trail", 1))


def sign(body: bytes) -> dict:
    t = str(int(time.time()))
    mac = hmac.new(SECRET.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return {"Authorization": f"Bearer {SECRET}", "X-SimHours-Signature": f"t={t},v1={mac}",
            "Content-Type": "application/json"}


class ContractThroughFrontDoor(Base):
    """Signed JSON-RPC to the real HTTP front door, the way Sim Hours calls it."""

    def setUp(self):
        super().setUp()
        self.httpd = serve(self.app, "127.0.0.1", 0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, tool, args):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": tool, "arguments": args}}).encode()
        req = urllib.request.Request(self.url, data=body, headers=sign(body), method="POST")
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())["result"]["structuredContent"]

    def test_deliver_over_http_reports_version_and_dedupes(self):
        a = self.call("deliver", ticket("h1", "th1"))
        self.assertEqual((a["status"] in ("handled", "deferred", "rejected"), a["served_by_version"]), (True, "1"))
        self.assertEqual(self.call("deliver", ticket("h1", "th1")), a)
        self.dep.start("halden-trail", 2)
        self.dep.switch("halden-trail", 2)
        self.assertEqual(self.call("deliver", ticket("h2", "th2"))["served_by_version"], "2")
        self.assertEqual(self.call("deliver", ticket("h3", "th1"))["served_by_version"], "1")

    def test_bad_signature_rejected_before_any_tool(self):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "deliver", "arguments": ticket("bad", "tb")}}).encode()
        hdr = sign(body); hdr["X-SimHours-Signature"] = "t=1,v1=00"
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(urllib.request.Request(self.url, data=body, headers=hdr, method="POST"), timeout=5)
        self.assertEqual(cm.exception.code, 401)
        self.assertEqual(self.rows(), [])


class RouterTests(unittest.TestCase):
    def test_routing_change_needs_reason_and_is_logged_and_replayed(self):
        with tempfile.TemporaryDirectory() as d:
            r = Router(root=d)
            with self.assertRaises(ValueError):
                r.set_route("implement", "codex", "m2", "  ")
            rec = r.set_route("implement", "codex", "m2", "implement failed the gate twice on m1")
            self.assertEqual(rec["previous"], ["claude-code", "claude-sonnet-5-5"])
            self.assertEqual(Router(root=d).route("implement"), ("codex", "m2"))
            self.assertEqual(r.set_route("implement", "codex", "m2", "same"), {})
            self.assertEqual(len(r.changes()), 1)

    def test_record_start_does_not_repeat_a_run_already_on_the_mirror(self):
        with tempfile.TemporaryDirectory() as d:
            mirror = Path(d) / "ledger" / "routing.jsonl"
            r = Router(root=Path(d) / "run", mirror=mirror, run_id="run-a")
            r.record_start("run run-a starts")
            n = len(mirror.read_text().splitlines())
            Router(root=Path(d) / "run2", mirror=mirror, run_id="run-a").record_start("run run-a starts")
            self.assertEqual(len(mirror.read_text().splitlines()), n)

    def test_examiner_must_differ_from_builder(self):
        with tempfile.TemporaryDirectory() as d:
            r = Router(root=d)
            with self.assertRaises(ValueError):
                r.route("examine", builder_model="claude-sonnet-5-5")
            r.set_route("examine", "claude-code", "claude-opus-5-5", "independent examiner")
            self.assertEqual(r.route("examine", builder_model="claude-sonnet-5-5")[1], "claude-opus-5-5")

    def test_effect_is_computed_from_ledger(self):
        with tempfile.TemporaryDirectory() as d:
            led = Ledger(d)
            r = Router(led, root=d)
            led.append("p", "implement", harness="h", model="claude-sonnet-5-5", cost=1.0, secs=10, outcome="fail")
            time.sleep(0.01)
            ch = r.set_route("implement", "h", "m2", "cheaper model")
            led.append("p", "implement", harness="h", model="m2", cost=0.2, secs=4, outcome="pass")
            e = r.effect("p", ch)
            self.assertEqual((e["cost_before"], e["cost_after"], e["pass_after"]), (1.0, 0.2, 1.0))


def setUpModule():
    global _legacy  # these tests exercise the hand-written Halden desk
    _legacy = mock.patch.dict(os.environ, {"HARNESS_LEGACY_HALDEN": "1"})
    _legacy.start()


def tearDownModule():
    _legacy.stop()


if __name__ == "__main__":
    unittest.main()


PANTRY = '''
LIMIT = {limit}

def handle(ctx, req):
    p = req["payload"]
    if req["kind"].startswith("schedule"):
        return {{"status": "handled", "summary": "report built", "rules": []}}
    if req["kind"] == "approval.decided":
        seen = ctx.event_seen(p["event_id"])
        if seen:
            return seen
        out = {{"status": "handled", "summary": "approved " + p["approval_id"], "rules": []}}
        ctx.event_done(p["event_id"], out)
        return out
    qty = int(p["quantity"])
    if qty > LIMIT:
        ctx.link_approval("ap-" + p["order_id"], p["order_id"])
        return {{"status": "deferred", "summary": "needs approval", "rules": ["limit=%d" % LIMIT]}}
    res, fresh = ctx.effect("reserve:" + p["order_id"], lambda: {{"reserved": qty}})
    return {{"status": "handled", "summary": "reserved %d fresh=%s" % (res["reserved"], fresh), "rules": ["limit=%d" % LIMIT]}}
'''


class AnyProduct(unittest.TestCase):
    """The harness is not tied to the refund desk: a different product, built from nothing but rules.py."""

    def setUp(self):
        from harness.traffic import attach_fleet, discover
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        for prod, limits in (("larkspur-pantry", (10, 4)), ("other-desk", (99,))):
            for i, lim in enumerate(limits, 1):
                (d / "products" / prod / f"v{i}").mkdir(parents=True)
                (d / "products" / prod / f"v{i}" / "rules.py").write_text(PANTRY.format(limit=lim))
        self.store = Store(d / "s.sqlite")
        self.app = App(SECRET, self.store, "r")
        self.catalog = discover(d / "products")
        self.fleet = attach_fleet(self.app, self.store, self.catalog, d / "s.sqlite", out_dir=d / "deliveries")
        self.dep = self.fleet.deployer

    def tearDown(self):
        self.dep.stop_all()
        self.tmp.cleanup()

    def d(self, rid, product, kind, payload):
        return tool_deliver(self.app, {"request_id": rid, "product_id": product, "kind": kind,
                                       "virtual_now": "2026-12-19T09:00:00Z", "payload": payload})

    def test_discovers_every_product(self):
        self.assertEqual(sorted(self.catalog), ["larkspur-pantry", "other-desk"])
        self.assertEqual(sorted(self.catalog["larkspur-pantry"]), [1, 2])

    def test_products_are_routed_separately_and_effects_run_once(self):
        a = self.d("1", "larkspur-pantry", "order.created", {"order_id": "o1", "quantity": 5})
        self.assertIn("reserved 5 fresh=True", a["summary"])
        b = self.d("2", "larkspur-pantry", "order.created", {"order_id": "o1", "quantity": 5})  # re-sent, new id
        self.assertIn("fresh=False", b["summary"])
        self.assertEqual(self.d("3", "other-desk", "order.created", {"order_id": "o9", "quantity": 50})["status"], "handled")

    def test_defer_then_approval_goes_to_pinned_version_then_dedupes(self):
        r = self.d("4", "larkspur-pantry", "order.created", {"order_id": "o2", "quantity": 20})
        self.assertEqual(r["status"], "deferred")
        self.dep.start("larkspur-pantry", 2)
        self.dep.switch("larkspur-pantry", 2)
        ev = {"event_id": "e1", "approval_id": "ap-o2"}
        a = self.d("5", "larkspur-pantry", "approval.decided", ev)
        self.assertEqual(a["served_by_version"], "1")  # the version that asked for it
        dup = self.d("6", "larkspur-pantry", "approval.decided", ev)
        self.assertEqual(dup["summary"], a["summary"])
        self.assertEqual(self.d("7", "larkspur-pantry", "order.created", {"order_id": "o3", "quantity": 5})["status"], "deferred")  # v2 limit 4

    def test_unknown_product_is_refused_not_misrouted(self):
        with self.assertRaises(Exception):
            self.d("8", "no-such", "order.created", {"order_id": "x", "quantity": 1})

    def test_schedule_job_is_work_not_a_ticket(self):
        r = self.d("9", "larkspur-pantry", "schedule.packing_report", {})
        self.assertEqual(r["summary"], "report built")
