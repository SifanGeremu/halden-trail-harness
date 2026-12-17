"""P1 exit check (live): create a test repo, an issue, and a commit naming both.
Run: python3 -m harness.smoke_p1   (needs GITHUB_APP_* and GITHUB_OWNER in .env)"""
import time

from harness.ledger import Ledger
from harness.repo import GitHubApp, load_env

load_env()
app = GitHubApp()
run_id = f"smoke-{int(time.time())}"
name = f"harness-smoke-{int(time.time())}"
t0 = time.time()
app.create_repo(name, private=True)
issue = app.create_issue(name, "Smoke: rule R1", "P1 exit check")["number"]
c = app.commit_file(name, "README.md", "smoke\n", "Add smoke file", issue, run_id)
msg = app.get_commit(name, c["commit"])["commit"]["message"]
assert f"Refs #{issue}" in msg and run_id in msg, msg
Ledger().append(name, "smoke", harness="repo.py", model="none", secs=time.time() - t0,
                outcome="ok", commit=c["commit"], run_id=run_id, issue=issue)
print("OK", name, c)
