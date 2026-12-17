import tempfile
import unittest

from harness.ledger import Ledger
from harness.repo import GitHubApp, commit_message


class FakeResp:
    def __init__(self, data, code=200):
        self._d, self.status_code, self.text = data, code, str(data)
        self.content = b"x" if data is not None else b""
    def json(self): return self._d
    def raise_for_status(self):
        if self.status_code >= 400: raise RuntimeError(self.text)


class FakeHTTP:
    def __init__(self): self.calls = []
    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if url.endswith("/users/me"): return FakeResp({"type": "User"})
        if "/contents/" in url and method == "GET": return FakeResp({}, 404)
        if "/contents/" in url: return FakeResp({"commit": {"sha": "abc123"}})
        if url.endswith("/issues"): return FakeResp({"number": 7})
        if url.endswith("/user/repos"): return FakeResp({"name": kw["json"]["name"]})
        return FakeResp({}, 404)
    def post(self, url, **kw):
        self.calls.append(("POST", url, kw)); return FakeResp({"token": "t"})


def make_app():
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives import serialization as s
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()).decode()
    return GitHubApp("1", pem, "me", installation_id="9", session=FakeHTTP())


class RepoTests(unittest.TestCase):
    def test_flow_repo_issue_commit(self):
        a = make_app()
        a.create_repo("p")
        n = a.create_issue("p", "rule R1")["number"]
        c = a.commit_file("p", "rules.py", "x=1", "Add R1", n, "run-1")
        self.assertEqual(c["commit"], "abc123")
        put = [x for x in a.http.calls if x[0] == "PUT"][0][2]["json"]
        self.assertIn("Refs #7, run run-1", put["message"])

    def test_message(self):
        self.assertTrue(commit_message("s", 3, "r").endswith("Refs #3, run r"))


class LedgerTests(unittest.TestCase):
    def test_totals_from_rows(self):
        with tempfile.TemporaryDirectory() as d:
            l = Ledger(d)
            l.append("p", "plan", harness="h", model="m", tokens=10, cost=0.5, secs=1, outcome="ok", commit="c1")
            l.append("p", "impl", harness="h", model="m", tokens=5, cost=0.25, secs=2, outcome="ok", commit="c2")
            self.assertEqual(l.totals("p")["tokens"], 15)
            self.assertEqual(l.totals("p")["cost"], 0.75)
            self.assertEqual(len(l.by_commit("p", "c1")), 1)


if __name__ == "__main__":
    unittest.main()
