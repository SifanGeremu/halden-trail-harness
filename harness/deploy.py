"""Deployment: each released version runs as its own process on its own port.

Tracks versions in the shared SQLite store, checks /health, knows which version is live,
and switches blue-green: the new version must be healthy before the pointer moves, and the
old one keeps running (draining) so tickets pinned to it finish on it.
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    product_id TEXT PRIMARY KEY, repo TEXT, checks_repo TEXT
);
CREATE TABLE IF NOT EXISTS versions (
    product_id TEXT, version INTEGER, rules_path TEXT, commit_sha TEXT,
    port INTEGER, token TEXT, pid INTEGER, state TEXT,
    gated_at REAL, live_from REAL,
    PRIMARY KEY (product_id, version)
);
CREATE TABLE IF NOT EXISTS ticket_pin (
    ticket_id TEXT PRIMARY KEY, product_id TEXT, version INTEGER, pinned_at REAL
);
CREATE TABLE IF NOT EXISTS molds (
    product_id TEXT, version INTEGER, path TEXT, sha TEXT,
    PRIMARY KEY (product_id, version)
);
"""


class DeployError(Exception):
    pass


def ensure_schema(store) -> None:
    with store.lock:
        store.conn.executescript(SCHEMA)
        store.conn.commit()


PASS_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "HARNESS_VAR", "HARNESS_READER_URL", "HARNESS_READER_TOKEN")


def child_env(**extra) -> dict:
    """A version process runs generated code, so it gets no keys: an allow-list, not a block-list."""
    env = {k: v for k, v in os.environ.items() if k in PASS_ENV or k.startswith("HALDEN_")}
    return dict(env, PYTHONPATH=str(ROOT), **extra)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get_json(url: str, timeout: float = 2.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


class Deployer:
    def __init__(self, store, state_path: str | Path, *, python: str = sys.executable,
                 require_gate: bool = False, health_timeout: float = 20.0,
                 clock=time.time):
        self.store = store
        self.state_path = str(state_path)
        self.python = python
        self.require_gate = require_gate
        self.health_timeout = health_timeout
        self.clock = clock
        self.procs: dict[tuple[str, int], subprocess.Popen] = {}
        self.guard = threading.RLock()
        ensure_schema(store)

    # -- records -----------------------------------------------------------
    def _row(self, product: str, version: int):
        with self.store.lock:
            return self.store.conn.execute(
                "SELECT * FROM versions WHERE product_id=? AND version=?", (product, int(version))).fetchone()

    def register(self, product: str, version: int, rules_path: str | Path, commit: str | None = None) -> None:
        with self.store.lock:
            self.store.conn.execute(
                "INSERT INTO versions (product_id, version, rules_path, commit_sha, state) VALUES (?,?,?,?, 'registered') "
                "ON CONFLICT(product_id, version) DO UPDATE SET rules_path=excluded.rules_path, "
                "commit_sha=COALESCE(excluded.commit_sha, versions.commit_sha)",
                (product, int(version), str(rules_path), commit))
            self.store.conn.commit()

    def mark_gated(self, product: str, version: int) -> None:
        """Called by the gate, and only the gate, once a version's checks pass."""
        with self.store.lock:
            self.store.conn.execute("UPDATE versions SET gated_at=? WHERE product_id=? AND version=?",
                                    (self.clock(), product, int(version)))
            self.store.conn.commit()

    def _set(self, product: str, version: int, **cols) -> None:
        names = ", ".join(f"{k}=?" for k in cols)
        with self.store.lock:
            self.store.conn.execute(f"UPDATE versions SET {names} WHERE product_id=? AND version=?",
                                    (*cols.values(), product, int(version)))
            self.store.conn.commit()

    def versions(self, product: str) -> list[dict]:
        with self.store.lock:
            rows = self.store.conn.execute(
                "SELECT product_id, version, commit_sha, port, pid, state, gated_at, live_from "
                "FROM versions WHERE product_id=? ORDER BY version", (product,)).fetchall()
        return [dict(r) for r in rows]

    def live(self, product: str) -> int | None:
        with self.store.lock:
            row = self.store.conn.execute(
                "SELECT version FROM versions WHERE product_id=? AND state='live'", (product,)).fetchone()
        return int(row["version"]) if row else None

    def commit_of(self, product: str, version: int) -> str | None:
        row = self._row(product, version)
        return row["commit_sha"] if row else None

    # -- processes ---------------------------------------------------------
    def endpoint(self, product: str, version: int) -> tuple[str, str] | None:
        row = self._row(product, version)
        if not row or not row["port"] or row["state"] in ("registered", "stopped", "failed"):
            return None
        return f"http://127.0.0.1:{row['port']}", row["token"]

    def healthy(self, product: str, version: int) -> bool:
        ep = self.endpoint(product, version)
        if not ep:
            return False
        try:
            h = _get_json(ep[0] + "/health")
        except Exception:
            return False
        return bool(h.get("ok")) and h.get("product") == product and int(h.get("version", -1)) == int(version)

    def start(self, product: str, version: int) -> dict:
        with self.guard:
            row = self._row(product, version)
            if not row:
                raise DeployError(f"{product} v{version} is not registered")
            if self.healthy(product, version):
                return self.status(product, version)
            last = None
            for _ in range(3):  # a free port can be taken between probe and bind
                port, token = _free_port(), secrets.token_hex(16)
                env = child_env(HARNESS_VERSION_TOKEN=token)
                proc = subprocess.Popen(
                    [self.python, "-m", "app_template.server", "--product", product, "--version", str(version),
                     "--rules", row["rules_path"], "--state", self.state_path, "--port", str(port)],
                    cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.procs[(product, int(version))] = proc
                keep = "live" if row["state"] == "live" else "starting"
                self._set(product, version, port=port, token=token, pid=proc.pid, state=keep)
                end = time.monotonic() + self.health_timeout
                while time.monotonic() < end:
                    if proc.poll() is not None:
                        break
                    if self.healthy(product, version):
                        if keep != "live":
                            self._set(product, version, state="healthy")
                        return self.status(product, version)
                    time.sleep(0.1)
                last = proc.poll()
                self.stop(product, version, mark="live" if keep == "live" else "failed")
            raise DeployError(f"{product} v{version} did not become healthy (exit {last})")

    def ensure_running(self, product: str, version: int) -> bool:
        """Restart a version whose process died. Returns True when it answers /health."""
        with self.guard:
            if self.healthy(product, version):
                return True
            row = self._row(product, version)
            if not row or row["state"] in ("registered", "stopped"):
                return False
            if row["state"] == "failed":
                self._set(product, version, state="starting")
            try:
                self.start(product, version)
            except DeployError:
                return False
            return True

    def stop(self, product: str, version: int, mark: str = "stopped") -> None:
        with self.guard:
            proc = self.procs.pop((product, int(version)), None)
            row = self._row(product, version)
            if proc is None and row and row["pid"] and mark == "stopped":
                try:
                    os.kill(int(row["pid"]), 15)
                except OSError:
                    pass
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if row:
                self._set(product, version, state=mark, pid=None)

    def stop_all(self) -> None:
        for (p, v) in list(self.procs):
            self.stop(p, v)

    # -- blue-green --------------------------------------------------------
    def switch(self, product: str, version: int) -> dict:
        """Make `version` live. It must be healthy now; the old live version keeps running."""
        with self.guard:
            row = self._row(product, version)
            if not row:
                raise DeployError(f"{product} v{version} is not registered")
            if self.require_gate and not row["gated_at"]:
                raise DeployError(f"{product} v{version} has not passed the gate")
            if not self.healthy(product, version):
                raise DeployError(f"{product} v{version} is not healthy; traffic stays where it is")
            old = self.live(product)
            now = self.clock()
            with self.store.lock:
                self.store.conn.execute("BEGIN IMMEDIATE")
                self.store.conn.execute(
                    "UPDATE versions SET state='draining' WHERE product_id=? AND state='live'", (product,))
                self.store.conn.execute(
                    "UPDATE versions SET state='live', live_from=? WHERE product_id=? AND version=?",
                    (now, product, int(version)))
                self.store.conn.commit()
            self.store.kv_set(f"live:{product}", str(int(version)))
            return {"product": product, "from": old, "to": int(version), "at": now}

    def status(self, product: str, version: int) -> dict:
        row = self._row(product, version)
        return dict(row) if row else {}

    def recover(self, product: str) -> None:
        """After a restart of the front door: re-adopt versions still answering, restart the rest."""
        for v in self.versions(product):
            if v["state"] in ("live", "draining", "healthy", "starting"):
                if not self.healthy(product, v["version"]):
                    self.ensure_running(product, v["version"])
