"""P6: hardening. Faults, duplicates and schedule jobs against the real Ctx, effect() and retry loop.
No model and no network: the world is in memory (harness.faults.MemWorld)."""
from unittest import mock
import contextlib
import io
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from app_template.server import VersionApp, generic_work, load_rules
from door import Store
from harness.faults import MemWorld
from harness.run_p6 import plan, main as run_main
from test_harness_p4 import GOOD

os.environ.setdefault("HALDEN_RETRY_BASE", "0.01")
WORLD = {"shop_get_order": {"quantity": 4}, "shop_reserve": {"ok": True}, "chat_request_approval": {"id": "ap1"}}


def req(rid, oid="o1", kind="ticket.created"):
    return {"request_id": rid, "kind": kind, "virtual_now": "2026-12-19T09:00:00Z", "payload": {"order_id": oid} if oid else {}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "rules.py").write_text(GOOD)
        self.world = MemWorld(WORLD)
        app = VersionApp(Store(d / "s.sqlite"), 1, None)
        app.world = self.world
        self.srv = SimpleNamespace(app=app, product="toy", version=1, rules=load_rules(str(d / "rules.py")))

    def tearDown(self):
        self.tmp.cleanup()

    def deliver(self, args):
        calls = []
        return generic_work(self.srv, args, calls)[0]


class Faults(Base):
    def test_503_on_a_read_is_retried(self):
        self.world.inject("shop_get_order", "503", "timeout")
        self.assertEqual(self.deliver(req("r1"))["status"], "handled")
        self.assertEqual(self.world.attempts["shop_get_order"], 3)
        self.assertEqual(len(self.world.writes("shop_reserve")), 1)

    def test_lost_reply_on_a_money_call_happens_once(self):
        self.world.inject("shop_reserve", "lost_reply")
        self.assertEqual(self.deliver(req("r1"))["status"], "handled")
        self.assertEqual(self.world.attempts["shop_reserve"], 2)
        self.assertEqual(len(self.world.writes("shop_reserve")), 1)

    def test_failed_delivery_then_redelivery_still_happens_once(self):
        self.world.inject("shop_reserve", "lost_reply", "fatal")  # ran, reply lost, retry refused
        with self.assertRaises(Exception):
            self.deliver(req("r1"))
        self.assertEqual(len(self.world.writes("shop_reserve")), 1)
        self.assertEqual(self.deliver(req("r1"))["status"], "handled")
        self.assertEqual(len(self.world.writes("shop_reserve")), 1)

    def test_fatal_before_the_call_runs_leaves_nothing_behind(self):
        self.world.inject("shop_reserve", "fatal")
        with self.assertRaises(Exception):
            self.deliver(req("r1"))
        self.assertEqual(self.world.writes(), [])
        self.assertEqual(self.deliver(req("r1b"))["status"], "handled")
        self.assertEqual(len(self.world.writes("shop_reserve")), 1)


class Duplicates(Base):
    def test_same_ticket_under_many_request_ids_acts_once(self):
        for i in range(5):
            self.deliver(req(f"r{i}"))
        self.assertEqual(len(self.world.writes("shop_reserve")), 1)

    def test_concurrent_duplicates_act_once(self):
        errs = []

        def go(i):
            try:
                self.deliver(req(f"c{i}"))
            except Exception as exc:  # pragma: no cover
                errs.append(exc)
        ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errs, [])
        self.assertEqual(len(self.world.writes("shop_reserve")), 1)

    def test_different_orders_each_act_once(self):
        for oid in ("o1", "o2", "o3"):
            self.deliver(req("a" + oid, oid))
            self.deliver(req("b" + oid, oid))
        self.assertEqual(len(self.world.writes("shop_reserve")), 3)


class ScheduleJobs(Base):
    def test_schedule_kinds_are_work_not_tickets(self):
        for k in ("schedule.daily", "schedule.weekly", "schedule.packing_report"):
            out = self.deliver(req("s-" + k, None, k))
            self.assertEqual(out["status"], "handled")
        self.assertEqual(self.world.executed, [])
        self.assertEqual(sum(self.world.attempts.values()), 0)

    def test_ticket_with_no_order_is_handed_to_a_person_not_guessed(self):
        out = self.deliver(req("n1", None))
        self.assertEqual(out["status"], "deferred")
        self.assertEqual(self.world.executed, [])


class Rehearsal(unittest.TestCase):
    def test_plan_names_every_paid_step_and_runs_nothing(self):
        steps = plan("halden-trail")
        self.assertTrue(any(s["paid"] for s in steps))
        self.assertTrue(all("cmd" in s and "why" in s for s in steps))

    def test_main_without_paid_flag_never_starts_a_paid_step(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(run_main(["halden-trail"]), 0)  # plan only: runs nothing
            self.assertEqual(run_main(["halden-trail", "--paid"]), 2)  # refused: needs --yes-spend too


def setUpModule():
    global _legacy  # these tests exercise the hand-written Halden desk
    _legacy = mock.patch.dict(os.environ, {"HARNESS_LEGACY_HALDEN": "1"})
    _legacy.start()


def tearDownModule():
    _legacy.stop()


if __name__ == "__main__":
    unittest.main()
