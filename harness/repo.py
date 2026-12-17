"""GitHub App identity: create product repos, issues, and traceable commits.

Env (.env): GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY (PEM text) or
GITHUB_APP_PRIVATE_KEY_PATH, GITHUB_INSTALLATION_ID (optional, discovered),
GITHUB_OWNER (account or org the app is installed on).
"""
from __future__ import annotations

import base64
import os
import time

import requests

API = "https://api.github.com"


def load_env(path: str = ".env") -> None:
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def commit_message(subject: str, issue: int, run_id: str) -> str:
    return f"{subject}\n\nRefs #{issue}, run {run_id}"


class GitHubApp:
    def __init__(self, app_id=None, private_key=None, owner=None,
                 installation_id=None, session=None):
        self.app_id = app_id or os.environ["GITHUB_APP_ID"]
        key = private_key or os.environ.get("GITHUB_APP_PRIVATE_KEY")
        if not key:
            key = open(os.environ["GITHUB_APP_PRIVATE_KEY_PATH"]).read()
        if "BEGIN" not in key and os.path.isfile(key.strip()):
            key = open(key.strip()).read()
        self.private_key = key.replace("\\n", "\n")
        self.owner = (owner or os.environ["GITHUB_OWNER"]).rstrip("/").split("/")[-1]
        self.installation_id = installation_id or os.environ.get("GITHUB_INSTALLATION_ID")
        self.http = session or requests.Session()
        self._token = None
        self._exp = 0.0

    def _jwt(self) -> str:
        import jwt
        now = int(time.time())
        return jwt.encode({"iat": now - 30, "exp": now + 540, "iss": str(self.app_id)},
                          self.private_key, algorithm="RS256")

    def _installation(self) -> str:
        if self.installation_id:
            return str(self.installation_id)
        r = self.http.get(f"{API}/app/installations",
                          headers={"Authorization": f"Bearer {self._jwt()}"}, timeout=20)
        r.raise_for_status()
        for i in r.json():
            if i["account"]["login"].lower() == self.owner.lower():
                self.installation_id = str(i["id"])
                return self.installation_id
        raise RuntimeError(f"app is not installed on {self.owner}")

    def token(self) -> str:
        if self._token and time.time() < self._exp - 60:
            return self._token
        r = self.http.post(f"{API}/app/installations/{self._installation()}/access_tokens",
                           headers={"Authorization": f"Bearer {self._jwt()}"}, timeout=20)
        r.raise_for_status()
        self._token = r.json()["token"]
        self._exp = time.time() + 3000
        return self._token

    def _req(self, method, path, **kw):
        h = {"Authorization": f"token {self.token()}",
             "Accept": "application/vnd.github+json"}
        r = self.http.request(method, f"{API}{path}", headers=h, timeout=30, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    def _owner_is_org(self) -> bool:
        return self._req("GET", f"/users/{self.owner}").get("type") == "Organization"

    def create_repo(self, name: str, private: bool = False, description: str = "") -> dict:
        body = {"name": name, "private": private, "description": description,
                "auto_init": True}
        path = f"/orgs/{self.owner}/repos" if self._owner_is_org() else "/user/repos"
        return self._req("POST", path, json=body)

    def create_issue(self, repo: str, title: str, body: str = "", labels=None) -> dict:
        return self._req("POST", f"/repos/{self.owner}/{repo}/issues",
                         json={"title": title, "body": body, "labels": labels or []})

    def commit_file(self, repo: str, path: str, content: str, subject: str,
                    issue: int, run_id: str, branch: str = "main") -> dict:
        """Create or update one file; the commit message names issue and run."""
        url = f"/repos/{self.owner}/{repo}/contents/{path}"
        body = {"message": commit_message(subject, issue, run_id),
                "content": base64.b64encode(content.encode()).decode(), "branch": branch}
        try:
            body["sha"] = self._req("GET", url, params={"ref": branch})["sha"]
        except RuntimeError:
            pass
        out = self._req("PUT", url, json=body)
        return {"commit": out["commit"]["sha"], "issue": issue, "run_id": run_id}

    def get_commit(self, repo: str, sha: str) -> dict:
        return self._req("GET", f"/repos/{self.owner}/{repo}/commits/{sha}")
