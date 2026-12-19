"""A whole run through the real front door against a fake Sim Hours, for two invented clients that
are nothing like each other. Model replies are recorded, so this costs $0. Real parts: relay item
handling, discovery, mold, sample capture, builder files, gate with mutation, rehearsal, version
processes, traffic, change-over. Also one test per audit finding that could be reproduced."""
import json
import os
import re
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

import door
from door import App, Store, run_order, tool_status
from harness.budget import Budget, BudgetError, BudgetLLM
from harness.faults import FakeSimHours, MemWorld
from harness.llm import FakeLLM
from harness.orchestrator import Harness
from harness.report import build as report


def obj(required, **props):
    return {"type": "object", "properties": {k: {"type": v} for k, v in props.items()}, "required": required}


def keyed(**props):
    props["idempotency_key"] = "string"
    return obj(list(props), **props)


# ---------------------------------------------------------------- an equipment rental desk (money)
DEPOSITS = {"b1": 4000, "b2": 10000, "b3": 2500, "b4": 17200, "b5": 8000}
RENTAL = {
    "people": [{"id": "mira", "name": "Mira", "role": "counter lead"},
               {"id": "omar", "name": "Omar", "role": "community kitchen scheduler"}],
    "answers": {"mira": "Damaged gear goes to a person. If details are missing, ask the customer. Friday is the cutoff for Monday.",
                "omar": "Deposits over the limit need approval in the approvals channel."},
    "policy": {"deposits": "R1 Small deposits. Refund a deposit of $100 or less at once. "
                           "R2 Large deposits. A deposit above $100 waits for approval in approvals."},
    "tools": {"desk_list_tickets": obj([]), "desk_get_ticket": obj(["ticket_id"], ticket_id="string"),
              "rental_get_booking": obj(["booking_id"], booking_id="string"),
              "rental_refund_deposit": keyed(booking_id="string", amount="integer"),
              "chat_request_approval": keyed(channel="string", amount="integer", subject="string")},
    "responses": {
        "desk_list_tickets": {"tickets": [{"ticket_id": f"t{i}"} for i in (1, 3, 5)]},
        "desk_get_ticket": lambda a: {"ticket_id": a["ticket_id"], "booking_id": "b" + a["ticket_id"][1:],
                                      "text": "Gear is back, please return my deposit."},
        "rental_get_booking": lambda a: {"booking_id": a["booking_id"], "deposit": DEPOSITS[a["booking_id"]]},
        "rental_refund_deposit": {"refund_id": "rf", "status": "ok"},
        "chat_request_approval": lambda a: {"approval_id": "ap-" + a["subject"]},
    },
}

RENTAL_APP = '''
def pay(ctx, ticket_id, booking_id, amount):
    ctx.effect("refund:" + ticket_id, lambda: ctx.call("rental_refund_deposit",
        {"booking_id": booking_id, "amount": amount, "idempotency_key": "refund:" + ticket_id}))


def handle(ctx, req):
    kind, p = req["kind"], req["payload"]
    if kind.startswith(("schedule", "refund.")):
        return {"status": "handled", "summary": "Daily summary filed.", "rules": []}
    if kind == "approval.decided":
        seen = ctx.event_seen(p["event_id"])
        if seen:
            return seen
        job = ctx.get("approval:" + p["approval_id"])
        if job and p["decision"] == "approved":
            pay(ctx, job["ticket"], job["booking"], job["amount"])
        out = {"status": "handled", "summary": "R2: decision applied.", "rules": ["R2"]}
        ctx.event_done(p["event_id"], out)
        return out
    tid = p.get("ticket_id")
    ticket = ctx.call("desk_get_ticket", {"ticket_id": tid})
    facts = ctx.read_message(ticket["text"], {"damaged": "boolean"})
    if not facts or facts["damaged"] is not False:
        return {"status": "deferred", "summary": "R1: handed to a person.", "rules": ["R1"]}
    booking = ctx.call("rental_get_booking", {"booking_id": ticket["booking_id"]})
    amount = booking["deposit"]
    if amount > LIMIT:
        ap, _ = ctx.effect("approval:" + tid, lambda: ctx.call("chat_request_approval",
            {"channel": "approvals", "amount": amount, "subject": tid, "idempotency_key": "approval:" + tid}))
        ctx.link_approval(ap["approval_id"], tid)
        ctx.put("approval:" + ap["approval_id"], {"ticket": tid, "booking": booking["booking_id"], "amount": amount})
        return {"status": "deferred", "summary": "R2: waiting for approval.", "rules": ["R2"]}
    pay(ctx, tid, booking["booking_id"], amount)
    return {"status": "handled", "summary": "R1: deposit refunded.", "rules": ["R1"]}
'''


def rental_checks(limit):
    def case(cid, rule, deposit, over, damaged=False):
        world = {"desk_get_ticket": {"ticket_id": "t9", "booking_id": "b9", "text": "back"},
                 "rental_get_booking": {"booking_id": "b9", "deposit": deposit},
                 "chat_request_approval": {"approval_id": "ap9"}}
        if damaged:
            expect = {"status": "deferred", "no_calls": ["rental_refund_deposit", "chat_request_approval"]}
        elif over:
            expect = {"status": "deferred", "no_calls": ["rental_refund_deposit"], "summary_contains": ["R2"],
                      "calls": [{"tool": "chat_request_approval", "args": {"amount": deposit, "channel": "approvals"}}],
                      "call_counts": {"chat_request_approval": 1}}
        else:
            expect = {"status": "handled", "no_calls": ["chat_request_approval"], "summary_contains": ["R1"],
                      "calls": [{"tool": "rental_refund_deposit", "args": {"amount": deposit, "booking_id": "b9"}}],
                      "call_counts": {"rental_refund_deposit": 1}}
        return {"id": cid, "rule": rule, "money": True, "kind": "ticket.created", "virtual_now": "2027-01-04T09:00:00Z",
                "payload": {"ticket_id": "t9"}, "world": world, "facts": {"damaged": damaged}, "expect": expect}

    def decided(cid, decision, pays):
        first = case(cid, "R2", limit + 1, True)
        expect = {"status": "handled", "summary_contains": ["R2"],
                  **({"calls": [{"tool": "rental_refund_deposit", "args": {"amount": limit + 1}}],
                      "call_counts": {"rental_refund_deposit": 1}} if pays else {"no_calls": ["rental_refund_deposit"]})}
        return dict(first, kind="approval.decided", payload={"approval_id": "ap9", "decision": decision, "event_id": "e1"},
                    steps=[{"kind": "ticket.created", "payload": {"ticket_id": "t9"}}], expect=expect)

    daily = {"id": "daily", "rule": "R1", "money": False, "kind": "schedule.daily", "payload": {},
             "expect": {"status": "handled", "no_calls": ["rental_refund_deposit"]}}
    cover = [case("idem", "D-idempotency", 4000, False),
             case("style", "D-reply-style", 4000, False),
             case("metric", "D-success-metric", 4000, False)]
    return [case("small", "R1", 4000, False), case("at", "R1", limit, False), case("over", "R2", limit + 1, True),
            case("big", "R2", 90000, True), case("damaged", "R1", 4000, False, True),
            decided("yes", "approved", True), decided("no", "rejected", False), daily] + cover


# ---------------------------------------------------------------- a clinic booking desk (no money)
CLINIC = {
    "people": [{"id": "priya", "name": "Priya", "role": "front desk"}],
    "answers": {"priya": "Missing details: ask the patient. Anything medical goes to a person. Nut allergies go to Priya."},
    "policy": {"moves": "B1 Open slots. Move a visit to the wanted slot only when that slot is open. "
                        "B2 Full slots. A slot that is not open is never booked."},
    "tools": {"inbox_list_cases": obj([]), "inbox_get_case": obj(["ticket_id"], ticket_id="string"),
              "diary_get_slot": obj(["slot_id"], slot_id="string"),
              "diary_move_visit": keyed(visit_id="string", slot_id="string")},
    "responses": {
        "inbox_list_cases": {"cases": [{"ticket_id": f"c{i}"} for i in (1, 2, 3)]},
        "inbox_get_case": lambda a: {"ticket_id": a["ticket_id"], "visit_id": "v-" + a["ticket_id"],
                                     "slot_id": "full" if a["ticket_id"] == "c9" else "s1", "text": "Please move me."},
        "diary_get_slot": lambda a: {"slot_id": a["slot_id"], "open": a["slot_id"] != "full", "hour": 18 if a["slot_id"] == "late" else 10},
        "diary_move_visit": {"status": "moved"},
    },
}

CLINIC_APP = '''
def handle(ctx, req):
    kind, p = req["kind"], req["payload"]
    if kind.startswith("schedule"):
        return {"status": "handled", "summary": "Report filed.", "rules": []}
    tid = p["ticket_id"]
    case = ctx.call("inbox_get_case", {"ticket_id": tid})
    slot = ctx.call("diary_get_slot", {"slot_id": case["slot_id"]})
    if not slot["open"] CUTOFF:
        return {"status": "handled", "summary": "B2: not booked, staff follow up.", "rules": ["B2"]}
    ctx.effect("move:" + tid, lambda: ctx.call("diary_move_visit",
        {"visit_id": case["visit_id"], "slot_id": case["slot_id"], "idempotency_key": "move:" + tid}))
    return {"status": "handled", "summary": "B1: visit moved.", "rules": ["B1"]}
'''


def clinic_checks(late_refused):
    def case(cid, rule, open_, hour, moved):
        return {"id": cid, "rule": rule, "money": False, "kind": "ticket.created", "virtual_now": "2027-01-04T09:00:00Z",
                "payload": {"ticket_id": "c7"},
                "world": {"inbox_get_case": {"ticket_id": "c7", "visit_id": "v7", "slot_id": "s7", "text": "move"},
                          "diary_get_slot": {"slot_id": "s7", "open": open_, "hour": hour}},
                "expect": {"status": "handled", "summary_contains": [rule],
                           **({"calls": [{"tool": "diary_move_visit", "args": {"visit_id": "v7", "slot_id": "s7"}}],
                               "call_counts": {"diary_move_visit": 1}, "effects_once": True}
                              if moved else {"no_calls": ["diary_move_visit"]})}}
    daily = {"id": "daily", "rule": "B1", "money": False, "kind": "schedule.daily", "payload": {},
             "expect": {"status": "handled", "no_calls": ["diary_move_visit"]}}
    def cover_case(cid, rule):
        c = case(cid, "B1", True, 10, True)
        c["rule"] = rule
        return c
    cover = [cover_case("idem", "D-idempotency"),
             cover_case("style", "D-reply-style"),
             cover_case("metric", "D-success-metric")]
    return [case("open", "B1", True, 10, True), case("full", "B2", False, 10, False),
            case("at17", "B2" if late_refused else "B1", True, 17, not late_refused),
            case("at16", "B1", True, 16, True), daily] + cover


def recorded(system, prompt, model):
    """The recorded model replies."""
    rental = "rental_" in prompt or "Deposit" in prompt or "deposit" in prompt
    if "interview questions" in system:
        ids = ["mira", "omar"] if rental else ["priya"]
        return json.dumps({"questions": {i: ["What are your limits?", "What happens daily?"] for i in ids}})
    if "interview answers into rules" in system:
        return json.dumps({"rules": [], "facts": [{"name": "damaged", "type": "boolean", "description": "gear damaged"}] if rental else []})
    if "extract facts" in system:
        return '{"damaged": false}'
    if "revise" in system:
        if rental:
            return json.dumps({"changed": [{"id": "R1", "text": "Refund a deposit of $50 or less at once."},
                                           {"id": "R2", "text": "A deposit above $50 waits for approval in approvals."}]})
        return json.dumps({"changed": [{"id": "B2", "text": "A slot that is not open, or at 17:00 or later, is never booked."}]})
    changed = "$50" in prompt or "17:00" in prompt
    if "examiner" in system:
        if "FAITHFUL" in prompt:
            stale = [] if rental else [{"id": "at17", "verdict": "wrong", "reason": "17:00 is refused since the change"}]
            return json.dumps({"verdicts": stale})
        cases = rental_checks(5000 if changed else 10000) if rental else clinic_checks(changed)
        return json.dumps({"cases": cases})
    if rental:
        return "```python\nLIMIT = %d\n%s```" % (5000 if changed else 10000, RENTAL_APP)
    return "```python\n" + CLINIC_APP.replace("CUTOFF", 'or slot["hour"] >= 17' if changed else "") + "```"


class Repo:
    owner = "example-org"

    def __init__(self):
        self.repos, self.commits = {}, []

    def create_repo(self, name, private=False, description=""):
        self.repos[name] = private

    def create_issue(self, repo, title, body=""):
        return {"number": 1}

    def commit_file(self, repo, path, content, subject, issue, run_id):
        self.commits.append((repo, path, issue, run_id))
        return {"commit": "%040x" % len(self.commits)}


class WholeRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HARNESS_LEGACY_HALDEN": "0", "HALDEN_RETRY_BASE": "0.01",
                                                "HALDEN_SAMPLES_DIR": str(self.d / "samples"), "HARNESS_STUB": "0"})
        self.env.start()
        self.llm, self.repo = FakeLLM(recorded), Repo()
        self.app = App("s", Store(self.d / "state.sqlite"), "https://example.test/harness")
        self.app.harness = Harness(self.app, llm=self.llm, publisher=self.repo, ledger_root=self.d / "ledger")
        self.sims, self.replies, self.n = [], {}, 0

    def tearDown(self):
        dep = getattr(self.app, "deployer", None)
        if dep:
            dep.stop_all()
        if self.app.harness.reader:
            self.app.harness.reader.close()
        for sim in self.sims:
            sim.close()
        self.env.stop()
        self.tmp.cleanup()

    # -- the relay, as Sim Hours drives it ----------------------------------
    def relay(self, **item):
        self.n += 1
        item.setdefault("message_id", f"m{self.n}")

        def fake(key, session, tool, args=None, timeout=35):
            if tool == "endpoint_reply":
                self.replies[args["message_id"]] = args["output"]
                return {"status": "accepted"}  # what the real relay answers
        with mock.patch.object(door, "_relay_tool", fake):
            door._relay_handle_item("k", [None], self.app, item)
        return self.replies.get(item["message_id"])

    def call(self, tool, **args):
        return self.relay(kind="call", tool=tool, args=args, sent_wall_ms=time.time() * 1000)

    def order(self, order_id, run_id, sim, client, kind="new_product", **extra):
        out = self.call("submit_order", order_id=order_id, run_id=run_id, kind=kind, client_name=client,
                        request_text=f"Automate the {client} desk.", world=sim.world(),
                        virtual_now="2027-01-04T09:00:00Z", **extra)
        end = time.monotonic() + 120
        while time.monotonic() < end:
            state = self.call("order_status", order_id=order_id)
            if state["state"] in ("live", "failed") or "PAUSED" in state["note"]:
                return out, state
            time.sleep(0.2)
        self.fail("order did not finish")

    def deliver(self, rid, product, kind, payload):
        return self.call("deliver", product_id=product, request_id=rid, kind=kind,
                         virtual_now="2027-01-04T10:00:00Z", payload=payload)

    def sim(self, client):
        sim = FakeSimHours(client)
        self.sims.append(sim)
        return sim

    def refunds(self, sim):
        return sorted((w["args"]["booking_id"], w["args"]["amount"]) for w in sim.live.writes("rental_refund_deposit"))

    def everything_said(self, sim):
        return json.dumps([sim.asked, sim.releases, sim.live.executed, [c[1] for c in self.llm.calls]])

    # ------------------------------------------------------------------------
    def rental_run(self):
        sim = self.sim(RENTAL)
        out, state = self.order("o1", "run-rental", sim, "Gear Shed")
        self.assertEqual(state["state"], "live", state)
        self.assertEqual(out["product_id"], "gear-shed")
        name, args = sim.releases[0]
        self.assertEqual((name, args["release"]["product_id"], args["release"]["version"]),
                         ("mark_build_complete", "gear-shed", "1.0.0"))
        self.assertEqual(sim.live.executed, [])  # nothing touched the live copy before the shift
        self.assertGreaterEqual(sim.resets, 1)

        sim.live.inject("rental_get_booking", "503", "503")
        sim.live.inject("rental_refund_deposit", "lost_reply")
        self.assertEqual(self.deliver("r1", "gear-shed", "ticket.created", {"ticket_id": "t1"})["status"], "handled")
        self.assertEqual(self.deliver("r1", "gear-shed", "ticket.created", {"ticket_id": "t1"})["status"], "handled")
        self.assertEqual(self.deliver("r2", "gear-shed", "ticket.created", {"ticket_id": "t1"})["status"], "handled")
        self.assertEqual(self.deliver("r3", "gear-shed", "ticket.created", {"ticket_id": "t4"})["status"], "deferred")
        for wid in ("w1", "w2"):  # the same decision, re-sent under a new webhook id
            self.relay(kind="webhook", type="approval.decided", webhook_id=wid, timestamp="2027-01-04T10:20:00Z",
                       data={"approval_id": "ap-t4", "decision": "approved"})
        self.relay(kind="webhook", type="refund.settled", webhook_id="w3", data={"refund_id": "rf"})
        self.assertEqual(self.deliver("s1", "gear-shed", "schedule.daily_summary", {})["status"], "handled")
        self.assertEqual(self.deliver("x1", "halden-trail", "ticket.created", {"ticket_id": "t3"}).get("status"), None)
        self.assertEqual(self.refunds(sim), [("b1", 4000), ("b4", 17200)])

        _, state = self.order("o2", "run-rental", sim, "Gear Shed", kind="change", product_id="gear-shed")
        self.assertEqual((state["state"], state.get("release")), ("live", "1.1.0"), state)
        self.assertEqual(sim.releases[-1][0], "report_change_live")
        after = self.deliver("r4", "gear-shed", "ticket.created", {"ticket_id": "t5"})  # $80: now needs approval
        self.assertEqual((after["status"], after["served_by_version"]), ("deferred", "2"))
        self.assertEqual(self.deliver("r5", "gear-shed", "ticket.created", {"ticket_id": "t3"})["status"], "handled")
        self.assertEqual(self.refunds(sim), [("b1", 4000), ("b3", 2500), ("b4", 17200)])
        return sim

    def clinic_run(self):
        sim = self.sim(CLINIC)
        _, state = self.order("o1", "run-clinic", sim, "Elm Clinic")  # same order id, same ticket store
        self.assertEqual(state["state"], "live", state)
        first = self.deliver("r1", "elm-clinic", "ticket.created", {"ticket_id": "c1"})
        self.assertEqual((first["status"], first["served_by_version"]), ("handled", "1"))
        self.deliver("r1", "elm-clinic", "ticket.created", {"ticket_id": "c1"})
        self.deliver("r2", "elm-clinic", "ticket.created", {"ticket_id": "c1"})
        self.assertEqual(len(sim.live.writes("diary_move_visit")), 1)
        _, state = self.order("o2", "run-clinic", sim, "Elm Clinic", kind="change", product_id="elm-clinic")
        self.assertEqual((state["state"], state.get("release")), ("live", "1.1.0"), state)
        return sim

    def test_two_unlike_clients_one_after_the_other_on_the_same_state(self):
        rental = self.rental_run()
        first_prompts = len(self.llm.calls)
        clinic = self.clinic_run()  # a second run on used state behaves like a first one
        self.assertEqual(self.app.store.kv_get("product_id"), "elm-clinic")
        self.assertEqual(len(list((self.d / "archive").iterdir())), 1)

        said = (self.everything_said(rental) + self.everything_said(clinic)).lower()
        self.assertNotRegex(said, r"halden|rosa|tomas|\bivy\b|refund-approvals|holiday")
        self.assertNotIn("Gear Shed", json.dumps([c[1] for c in self.llm.calls[first_prompts:]]))

        self.assertEqual(Budget(self.d, "run-clinic").spent(), 0.0)
        self.assertTrue(any(private for private in self.repo.repos.values()))
        self.assertTrue(any(not private for private in self.repo.repos.values()))
        self.assertEqual({c[3] for c in self.repo.commits}, {"run-rental", "run-clinic"})
        self.assertFalse(any(path == "checks.json" and not repo.endswith("-checks") for repo, path, *_ in self.repo.commits))
        text = report(self.d, "run-rental")
        self.assertIn("PASS", text)
        self.assertIn("from order to live", text)

    def test_a_restarted_front_door_serves_the_same_app(self):
        sim = self.sim(RENTAL)
        _, state = self.order("o1", "run-restart", sim, "Gear Shed")
        self.assertEqual(state["state"], "live", state)
        old_reader = self.app.harness.reader
        app = App("s", Store(self.d / "state.sqlite"), "https://example.test/harness")
        app.harness = Harness(app, llm=self.llm, publisher=self.repo, ledger_root=self.d / "ledger")
        old_reader.close()
        self.app.deployer.procs.clear()  # as if the old door process had died
        self.app = app
        app.harness.restore()
        self.assertEqual(self.deliver("r1", "gear-shed", "ticket.created", {"ticket_id": "t1"})["status"], "handled")
        self.assertEqual(self.refunds(sim), [("b1", 4000)])

    def test_stop_file_refuses_new_money_and_still_answers(self):
        sim = self.sim(RENTAL)
        _, state = self.order("o1", "run-stop", sim, "Gear Shed")
        self.assertEqual(state["state"], "live", state)
        (self.d / "STOP").write_text("")
        out = self.deliver("r1", "gear-shed", "ticket.created", {"ticket_id": "t1"})
        self.assertEqual(out["status"], "deferred")
        self.assertEqual(sim.live.writes(), [])

    def test_failed_gate_never_reaches_mark_build_complete_and_resumes(self):
        good = self.llm.fn
        self.llm.fn = lambda s, p, m: "```python\ndef handle(ctx, req):\n    return {}\n```" if "careful engineer" in s else good(s, p, m)
        sim = self.sim(CLINIC)
        _, state = self.order("o1", "run-gate", sim, "Elm Clinic")
        self.assertEqual(state["state"], "testing", state)
        self.assertIn("PAUSED", state["note"])
        self.assertEqual(sim.releases, [])
        asked = len(sim.asked)
        self.llm.fn = good
        run_order(self.app, "o1")
        self.assertEqual(tool_status(self.app, {"order_id": "o1"})["state"], "live")
        self.assertEqual(len(sim.asked), asked)  # nobody is interviewed twice

    def test_stub_mode_needs_no_model(self):
        self.app.harness.stub = True
        self.app.harness.llm_override = FakeLLM(lambda *a: self.fail("stub mode called a model"))
        sim = self.sim(CLINIC)
        _, state = self.order("o1", "run-stub", sim, "Elm Clinic")
        self.assertEqual(state["state"], "live", state)
        self.deliver("r1", "elm-clinic", "ticket.created", {"ticket_id": "c1"})
        self.assertEqual(sim.live.writes(), [])
        _, state = self.order("o2", "run-stub", sim, "Elm Clinic", kind="change", product_id="elm-clinic")
        self.assertEqual((state["state"], state.get("release")), ("live", "1.1.0"), state)

    def test_before_any_app_is_live_a_delivery_does_nothing_and_is_not_stored(self):
        out = self.deliver("early", "whatever", "ticket.created", {"ticket_id": "t1"})
        self.assertEqual(out["status"], "deferred")
        self.assertEqual(self.app.store.claim("early")[0], "owner")


class AuditFindings(unittest.TestCase):
    def test_decimal_or_unknown_arguments_never_reach_a_money_tool(self):
        from harness.check_runner import FakeCtx, subset
        from harness.safety import ArgError
        schemas = {"pay_refund": keyed(amount="integer")}
        ctx = FakeCtx({}, schemas)
        self.assertTrue(subset(17200, Decimal("17200")))  # the gate's comparison cannot tell them apart
        for args in ({"amount": Decimal("17200"), "idempotency_key": "k"}, {"amount": 172.0, "idempotency_key": "k"},
                     {"amount": 17200, "idempotency_key": "k", "amount_cents": 1}, {"idempotency_key": "k"}):
            with self.assertRaises(ArgError):
                ctx.call("pay_refund", args)
        with self.assertRaises(ArgError):
            ctx.call("mark_build_complete", {})

    def test_plain_answers_survive_without_a_model(self):
        from harness.mold import build_mold
        mold = build_mold("p", {"qa": [{"persona": "a", "question": "q", "answer":
                                        "Friday is the cutoff for Monday. Nut allergies go to Priya."}], "policy": []})
        text = " ".join(r.text for r in mold.rules)
        self.assertIn("cutoff for Monday", text)
        self.assertIn("go to Priya", text)

    def test_job_titles_containing_it_are_not_it(self):
        from harness.discovery import role_of
        for title in ("Community editor", "Kitchen scheduler"):
            self.assertNotEqual(role_of({"role": title, "about": "", "name": "x"}), "systems")
        self.assertEqual(role_of({"role": "IT", "about": "", "name": "x"}), "systems")

    def test_generated_code_cannot_reach_tokens(self):
        from app_template.server import Ctx, Surface
        from harness.builder import scan
        from harness.deploy import child_env
        for code in ("ctx.app", "ctx.store", "getattr(ctx, 'app')", "ctx.call.__self__", "json.codecs.sys"):
            self.assertTrue(scan(f"import json\ndef handle(ctx, req):\n    return {code}"), code)
        with tempfile.TemporaryDirectory() as d:
            surface = Surface(Ctx(App("s", Store(Path(d) / "s.sqlite"), "r"), "p", 1, []))
            self.assertFalse(hasattr(surface, "app") or hasattr(surface, "store"))
        keys = {"GITHUB_APP_PRIVATE_KEY": "x", "SIMHOURS_RELAY_KEY": "x", "ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "x"}
        with mock.patch.dict(os.environ, keys):
            self.assertFalse(set(keys) & set(child_env()))

    def test_saved_samples_are_whole_json(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"HALDEN_SAMPLES_DIR": d}):
            MemWorld({"desk_get": {"text": "x" * 900}}).call("desk_get", {})
            self.assertEqual(len(json.loads((Path(d) / "desk_get.jsonl").read_text())["response"]["text"]), 900)

    def test_a_cap_stops_model_calls_before_they_are_paid_and_repeats_are_free(self):
        with tempfile.TemporaryDirectory() as d:
            inner = FakeLLM(lambda *a: "hi")
            with self.assertRaises(BudgetError):
                BudgetLLM(inner, Budget(d, "r", run_cap=0.01)).complete("s", "p", "claude-opus-5-5")
            self.assertEqual(inner.calls, [])
            for _ in range(2):  # a resumed run replays the reply instead of paying again
                BudgetLLM(inner, Budget(d, "r")).complete("s", "p", "claude-opus-5-5")
            self.assertEqual(len(inner.calls), 1)


if __name__ == "__main__":
    unittest.main()
