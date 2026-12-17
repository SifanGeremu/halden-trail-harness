import tempfile
import unittest

from harness.discovery import Discovery, parse_view, role_of
from harness.mold import Mold, build_mold, diff

ANS = {
    "rosa": "At least 70% of routine tickets closed without a person, zero policy breaches. "
            "R11 Hand to a person. An injury or safety incident; a legal threat; an open payment "
            "dispute; more than 3 returns in the last 90 days.",
    "tomas": "R5 Shipping. Label is free when it is our error; otherwise $8 label fee once.\n"
             "R6 Cap. Never more than paid. R10 Approval. Above $250 waits for approval; $250 exactly does not. "
             "Refunds go to the original payment method.",
    "ivy": "R1 Return window. Unused items within 30 days get a full refund.\n"
           "R2 Late returns. Day 31 to 60 get store credit.\nR3 Defects. Covered 1 year.\n"
           "R4 Final sale. Cannot be returned unless defective.\nR7 Incomplete returns. 15% deduction.\n"
           "R8 Gifts. Store credit only.\nR9 Identification. Order number or matching email.\n"
           "R12 Kits. Kit price x part list price / sum. It depends on the part. "
           "Replies are plain and short, signed Halden Trail Support.",
    "sam": "Test mode only; idempotency keys on every money call; retry 503s.",
}
VIEW = {"personas": [
    {"id": "rosa", "name": "Rosa Mendes", "role": "head of customer operations", "ask_about": "success, hand-off"},
    {"id": "tomas", "name": "Tomas Reyes", "role": "finance lead", "ask_about": "approvals, fees", "suggested_questions": ["What is the limit?"]},
    {"id": "ivy", "name": "Ivy Chen", "role": "support team lead", "ask_about": "return rules"},
    {"id": "sam", "name": "Sam Okoro", "role": "IT", "ask_about": "systems, retries"}]}


class Fake:
    def __init__(self, fail_first=False):
        self.calls, self.fail = [], fail_first

    def call(self, tool, args=None):
        self.calls.append((tool, args))
        if tool == "view":
            return VIEW
        if tool == "policy_list":
            return {"pages": []}
        if tool == "ask_person":
            if self.fail:
                self.fail = False
                raise TimeoutError("timed out")
            return {"answer": ANS[args["persona_id"]]}
        raise AssertionError(tool)


class P2(unittest.TestCase):
    def run_disc(self, **kw):
        d = tempfile.mkdtemp()
        w = Fake(**kw)
        disc = Discovery(w, "halden", "o1", root=d, sleep=lambda s: None, reserve=10)
        return disc, w, disc.run(), d

    def test_mold_has_r1_to_r12_with_sources(self):
        _, _, res, d = self.run_disc()
        m = build_mold("halden", res)
        ids = {r.id for r in m.rules}
        for i in range(1, 13):
            self.assertIn(f"R{i}", ids)
        self.assertEqual(m.rule("R1").source, "ivy:q1")
        self.assertFalse(m.rule("R1").is_default)

    def test_defaults_marked_with_reason(self):
        _, _, res, _ = self.run_disc()
        m = build_mold("halden", res)
        for r in m.defaults():
            self.assertTrue(r.reason)
            self.assertEqual(r.source, "default")
        res["qa"] = [q for q in res["qa"] if q["persona"] != "sam"]
        self.assertIn("D-idempotency", {r.id for r in build_mold("halden", res).defaults()})

    def test_followup_and_retry_and_budget(self):
        disc, w, res, _ = self.run_disc(fail_first=True)
        self.assertTrue(any(q["topic"] == "follow-up" for q in res["qa"]))
        self.assertLessEqual(disc.asked, 60 - 10)
        self.assertTrue(disc.ask("ivy", "change?", change=True) is not None or disc.left() <= 0)

    def test_roles_and_view(self):
        ps = parse_view(VIEW)["personas"]
        self.assertEqual([role_of(p) for p in ps], ["success", "finance", "rules", "systems"])

    def test_roundtrip_and_diff(self):
        _, _, res, d = self.run_disc()
        m = build_mold("halden", res)
        sha = m.save(d + "/mold.yaml")
        m2 = Mold.load(d + "/mold.yaml")
        self.assertEqual(sha, m2.sha())
        m2.rule("R10").text = "Above $500 waits."
        self.assertEqual(diff(m, m2)["changed"], ["R10"])


PANTRY = {"personas": [
    {"id": "dana", "name": "Dana", "role": "pantry manager", "ask_about": "success"},
    {"id": "lee", "name": "Lee", "role": "volunteer lead", "ask_about": "pickup rules"}]}
PA = {"dana": "We want most orders packed same day. Never hand out more than 5 boxes per household per week. "
              "Anything over $200 of donated stock needs my sign-off.",
      "lee": "Pickups happen within 2 days of packing. If the household name is missing, call them. "
             "Allergy requests always go to a volunteer."}


class Pantry(Fake):
    def call(self, tool, args=None):
        if tool == "view": return PANTRY
        if tool == "policy_list": return {}
        if tool == "ask_person": return PA[args["persona_id"]]
        raise AssertionError(tool)


class Unknown(unittest.TestCase):
    def test_other_client_gets_a_sourced_mold(self):
        d = tempfile.mkdtemp()
        res = Discovery(Pantry(), "pantry", "o1", root=d, sleep=lambda s: None).run()
        m = build_mold("pantry", res)
        real = [r for r in m.rules if not r.is_default]
        self.assertTrue(any("5 boxes" in r.text for r in real))
        self.assertTrue(all(r.source and ":" in r.source for r in real))
        self.assertTrue(all(r.reason for r in m.defaults()))
        self.assertIn("D-idempotency", {r.id for r in m.defaults()})


if __name__ == "__main__":
    unittest.main()
