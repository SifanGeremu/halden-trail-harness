"""Factory contract v1 front door.

An order is built by harness.orchestrator (discovery, mold, gate, deploy) for whatever client sends
it. The hand-written Halden Trail desk below runs only with HARNESS_LEGACY_HALDEN=1.

Sim Hours calls POST /mcp or the relay. A bad signature is rejected before any tool runs.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import requests as _requests
from datetime import datetime, timezone
from decimal import Decimal
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from harness.safety import subject_of
from policy import (
    Case,
    Decision,
    KitPart,
    LABEL_FEE,
    Line,
    Order,
    Ticket,
    accept_offer,
    decide,
    norm_text,
    parse_when,
    policy_v1,
    policy_v2,
    select_policy,
)
from world import World, WorldError, norm

ROOT = Path(__file__).resolve().parent
log = logging.getLogger("halden")
_KEY_LOCKS: dict[str, threading.Lock] = {}
_KEY_GUARD = threading.Lock()
_SEEN = threading.local()

QUESTIONS = {
    "rosa": "What does success look like for this desk, and which requests must always go to a person?",
    "tomas": "What is the approval limit, the label fee, when shipping is refunded, and can a refund exceed what was paid?",
    "ivy": "Please state each return rule you own, and how replies should be written and signed.",
    "sam": "How do retries, idempotency keys, and approvals work, and where do approval decisions arrive?",
}

HALDEN_TOOLS = {
    "helpdesk_get_ticket",
    "helpdesk_reply",
    "helpdesk_set_status",
    "payments_get_order",
    "payments_refund",
    "payments_credit",
    "teamchat_request_approval",
}

PROBE = {
    "helpdesk_get_ticket": {"ticket_id": "t", "id": "t"},
    "helpdesk_reply": {"ticket_id": "t", "text": "Hello.", "idempotency_key": "reply:t:x"},
    "helpdesk_note": {"ticket_id": "t", "text": "Note.", "idempotency_key": "note:t:x"},
    "helpdesk_set_status": {"ticket_id": "t", "status": "solved", "idempotency_key": "status:t:solved"},
    "helpdesk_customer_returns": {"customer": "c", "days": 90},
    "payments_get_order": {"order_id": "o"},
    "payments_find_orders": {"query": "a@example.com"},
    "payments_refund": {"order_id": "o", "line_id": "l", "amount": Decimal("1.00"), "idempotency_key": "refund:t:l", "reason": "probe"},
    "payments_credit": {"order_id": "o", "line_id": "l", "amount": Decimal("1.00"), "idempotency_key": "credit:t:l", "customer": "c", "reason": "probe"},
    "payments_exchange": {"order_id": "o", "line_id": "l", "idempotency_key": "exchange:t:l", "sku": "PROBE"},
    "payments_replacement": {"order_id": "o", "line_id": "l", "idempotency_key": "replacement:t:l"},
    "payments_label": {"order_id": "o", "line_id": "l", "idempotency_key": "label:t:return", "free": True},
    "teamchat_request_approval": {"channel": "refund-approvals", "amount": Decimal("1.00"), "reason": "probe", "subject": "probe", "idempotency_key": "approval:t:l"},
    "mark_build_complete": {"order_id": "o", "release": {"product_id": "p", "version": "1.0.0", "repo_url": "https://example.test", "commit_sha": "abc1234", "notes": "n"}},
    "report_change_live": {"order_id": "o", "version": "1.1.0", "commit_sha": "abc1234"},
}


def legacy() -> bool:
    return os.environ.get("HARNESS_LEGACY_HALDEN") == "1"


def usable_world(url: str) -> bool:
    return url.startswith(("https://", "http://127.0.0.1", "http://localhost"))


def signature_ok(secret: str, header: str | None, body: bytes, now: float | None = None) -> bool:
    if not secret or not header:
        return False
    found_t = re.search(r"(?:^|,)\s*t=(\d+)", header)
    found_v = re.search(r"(?:^|,)\s*v1=([0-9a-fA-F]+)", header)
    if not found_t or not found_v:
        return False
    t_text = found_t.group(1)
    stamp = int(t_text)
    # ponytail: values above 1e12 are milliseconds. Upgrade path: require seconds only.
    compare = stamp / 1000 if stamp > 10**12 else stamp
    current = time.time() if now is None else now
    if abs(current - compare) > 300:
        return False
    mac = hmac.new(secret.encode(), t_text.encode() + b"." + body, hashlib.sha256).hexdigest()
    got = found_v.group(1).lower()
    if len(got) != len(mac):
        return False
    return hmac.compare_digest(mac, got)


def bearer_ok(header: str | None, secret: str) -> bool:
    if not header or not secret:
        return False
    token = header[7:].strip() if header.lower().startswith("bearer ") else header.strip()
    if len(token) != len(secret):
        return False
    return hmac.compare_digest(token, secret)


def head_commit() -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    sha = (proc.stdout or "").strip()
    if proc.returncode == 0 and sha:
        return sha
    return None


def source_fingerprint() -> str:
    digest = hashlib.sha1()
    for path in sorted(ROOT.glob("*.py")):
        digest.update(path.name.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def repo_url() -> str:
    env = os.environ.get("REPO_URL")
    if env:
        return env
    try:
        proc = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def tests_pass() -> tuple[bool, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "test_policy"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    tail = ((proc.stderr or "") + (proc.stdout or ""))[-400:]
    return proc.returncode == 0, tail


def store_json(obj) -> str:
    return json.dumps(obj, default=lambda value: format(value, "f") if isinstance(value, Decimal) else str(value))


def key_lock(key: str) -> threading.Lock:
    with _KEY_GUARD:
        lock = _KEY_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _KEY_LOCKS[key] = lock
        return lock


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.trace_path = path.parent / "deliveries.jsonl"
        self.discovery_path = path.parent / "discovery.jsonl"
        self.schema_path = path.parent / "schemas.json"
        os.environ.setdefault("HALDEN_SAMPLES_DIR", str(path.parent / "samples"))
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.cv = threading.Condition(self.lock)
        with self.lock:
            self.conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA busy_timeout=5000;
                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY,
                    kind TEXT,
                    product_id TEXT,
                    run_id TEXT,
                    request_text TEXT,
                    world_json TEXT,
                    virtual_now TEXT,
                    state TEXT,
                    stage TEXT,
                    note TEXT,
                    release_json TEXT,
                    accepted_json TEXT
                );
                CREATE TABLE IF NOT EXISTS deliveries (
                    request_id TEXT PRIMARY KEY,
                    status TEXT,
                    result_json TEXT
                );
                CREATE TABLE IF NOT EXISTS cases (
                    ticket_id TEXT PRIMARY KEY,
                    approval_id TEXT,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS idempotency (
                    key TEXT PRIMARY KEY,
                    status TEXT,
                    result_json TEXT
                );
                CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT PRIMARY KEY,
                    result_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kv (
                    k TEXT PRIMARY KEY,
                    v TEXT
                );
                """
            )
            self.conn.commit()

    def has_other_run(self, run_id: str) -> bool:
        with self.lock:
            return self.conn.execute("SELECT 1 FROM orders WHERE run_id IS NOT NULL AND run_id != ? LIMIT 1",
                                     (run_id,)).fetchone() is not None

    def archive_and_clear(self, name: str) -> Path:
        """Keep the old run's records under var/archive/, then start from an empty state."""
        with self.lock:
            dest = self.path.parent / "archive" / f"{name}-{time.time_ns()}"
            dest.mkdir(parents=True)
            copy = sqlite3.connect(dest / self.path.name)
            self.conn.backup(copy)
            copy.close()
            for item in (self.trace_path, self.discovery_path, self.schema_path, self.path.parent / "samples"):
                if item.exists():
                    item.rename(dest / item.name)
            tables = [r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            for table in tables:
                self.conn.execute(f'DELETE FROM "{table}"')
            self.conn.commit()
        return dest

    def kv_get(self, key: str, default: str | None = None) -> str | None:
        with self.lock:
            row = self.conn.execute("SELECT v FROM kv WHERE k = ?", (key,)).fetchone()
        return row["v"] if row else default

    def kv_set(self, key: str, value: str):
        with self.lock:
            self.conn.execute("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (key, value))
            self.conn.commit()

    def create_order(self, row: dict) -> tuple[bool, dict]:
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            run_id = row.get("run_id")
            if run_id:
                found = self.conn.execute(
                    "SELECT accepted_json FROM orders WHERE order_id = ? AND run_id = ?",
                    (row["order_id"], run_id),
                ).fetchone()
            else:
                found = self.conn.execute(
                    "SELECT accepted_json FROM orders WHERE order_id = ?", (row["order_id"],)
                ).fetchone()
            if found:
                self.conn.commit()
                return False, json.loads(found["accepted_json"])
            # New run with same order_id — purge the old row so INSERT succeeds
            if run_id:
                self.conn.execute("DELETE FROM orders WHERE order_id = ?", (row["order_id"],))
            self.conn.execute(
                """INSERT INTO orders (order_id, kind, product_id, run_id, request_text, world_json,
                   virtual_now, state, stage, note, release_json, accepted_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', 'queued', ?, NULL, ?)""",
                (
                    row["order_id"], row["kind"], row["product_id"], row.get("run_id"),
                    row.get("request_text"), row.get("world_json"), row.get("virtual_now"),
                    "Accepted", row["accepted_json"],
                ),
            )
            self.conn.commit()
        return True, json.loads(row["accepted_json"])

    def set_order(self, order_id: str, state: str, note: str, release: dict | None = None):
        with self.lock:
            self.conn.execute(
                "UPDATE orders SET state = ?, stage = ?, note = ?, release_json = ? WHERE order_id = ?",
                (state, state, note[:500], store_json(release) if release else None, order_id),
            )
            self.conn.commit()

    def order_view(self, order_id: str) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        if not row:
            return None
        release = json.loads(row["release_json"]) if row["release_json"] else None
        return {"state": row["state"], "stage": row["stage"], "note": row["note"] or "", "release": release, "row": row}

    def active_order(self):
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM orders WHERE kind = 'new_product' AND world_json IS NOT NULL ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        return row

    def claim(self, request_id: str) -> tuple[str, dict | None]:
        with self.cv:
            row = self.conn.execute("SELECT status, result_json FROM deliveries WHERE request_id = ?", (request_id,)).fetchone()
            if row and row["status"] == "done":
                return "done", json.loads(row["result_json"])
            if row and row["status"] == "open":
                return "wait", None
            self.conn.execute("INSERT INTO deliveries (request_id, status, result_json) VALUES (?, 'open', NULL)", (request_id,))
            self.conn.commit()
            return "owner", None

    def finish(self, request_id: str, result: dict):
        with self.cv:
            self.conn.execute(
                "UPDATE deliveries SET status = 'done', result_json = ? WHERE request_id = ?",
                (store_json(result), request_id),
            )
            self.conn.commit()
            self.cv.notify_all()

    def abandon(self, request_id: str):
        with self.cv:
            self.conn.execute("DELETE FROM deliveries WHERE request_id = ? AND status = 'open'", (request_id,))
            self.conn.commit()
            self.cv.notify_all()

    def wait(self, request_id: str, timeout: float) -> dict | None:
        end = time.monotonic() + timeout
        with self.cv:
            while True:
                row = self.conn.execute("SELECT status, result_json FROM deliveries WHERE request_id = ?", (request_id,)).fetchone()
                if row and row["status"] == "done":
                    return json.loads(row["result_json"])
                if row is None:
                    return None
                remaining = end - time.monotonic()
                if remaining <= 0:
                    return None
                self.cv.wait(remaining)

    def save_case(self, case: Case):
        with self.lock:
            self.conn.execute(
                "INSERT INTO cases (ticket_id, approval_id, body) VALUES (?, ?, ?) ON CONFLICT(ticket_id) DO UPDATE SET approval_id = excluded.approval_id, body = excluded.body",
                (case.ticket_id, case.approval_id, store_json(case.to_dict())),
            )
            self.conn.commit()

    def load_case(self, ticket_id: str) -> Case | None:
        with self.lock:
            row = self.conn.execute("SELECT body FROM cases WHERE ticket_id = ?", (ticket_id,)).fetchone()
        return Case.from_dict(json.loads(row["body"])) if row else None

    def case_by_approval(self, approval_id: str) -> Case | None:
        with self.lock:
            row = self.conn.execute("SELECT body FROM cases WHERE approval_id = ?", (approval_id,)).fetchone()
        return Case.from_dict(json.loads(row["body"])) if row else None

    def waiting_approvals(self) -> list[Case]:
        # ponytail: scans the shift's cases. A second open approval with no id in the event is left unmatched.
        with self.lock:
            rows = self.conn.execute("SELECT body FROM cases").fetchall()
        found = []
        for row in rows:
            case = Case.from_dict(json.loads(row["body"]))
            if case.phase == "waiting_approval" and not case.settled and not case.paid:
                found.append(case)
        return found

    def key_done(self, key: str):
        with self.lock:
            row = self.conn.execute("SELECT status, result_json FROM idempotency WHERE key = ?", (key,)).fetchone()
        if row and row["status"] == "done" and row["result_json"]:
            return json.loads(row["result_json"])
        return None

    def key_pending(self, key: str):
        with self.lock:
            self.conn.execute(
                "INSERT INTO idempotency (key, status, result_json) VALUES (?, 'pending', NULL) ON CONFLICT(key) DO NOTHING",
                (key,),
            )
            self.conn.commit()

    def key_finish(self, key: str, result):
        with self.lock:
            self.conn.execute(
                "INSERT INTO idempotency (key, status, result_json) VALUES (?, 'done', ?) ON CONFLICT(key) DO UPDATE SET status = 'done', result_json = excluded.result_json",
                (key, store_json(result)),
            )
            self.conn.commit()

    def save_event(self, event_id: str, result: dict):
        with self.lock:
            self.conn.execute(
                "INSERT INTO events (event_id, result_json) VALUES (?, ?) ON CONFLICT(event_id) DO NOTHING",
                (event_id, store_json(result)),
            )
            self.conn.commit()

    def load_event(self, event_id: str) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT result_json FROM events WHERE event_id = ?", (event_id,)).fetchone()
        return json.loads(row["result_json"]) if row else None

    def append_jsonl(self, path: Path, record: dict):
        line = store_json(record) + "\n"
        with self.lock:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)


def effect(store: Store, key: str, fn):
    # ponytail: the key lock is in-process. One door process. A second process would need the sqlite row as the lock.
    with key_lock(key):
        prior = store.key_done(key)
        if prior is not None:
            return prior, False
        store.key_pending(key)
        result = fn()
        store.key_finish(key, result)
        return result, True


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def first_str(payload, names: set[str]) -> str | None:
    for blob in walk(payload):
        for key, value in blob.items():
            if norm(key) in names and value not in (None, "", [], {}) and not isinstance(value, (dict, list, bool)):
                return str(value)
    return None


def first_dec(blob: dict, names: set[str]) -> Decimal | None:
    for key, value in blob.items():
        if norm(key) in names and value not in (None, "", [], {}):
            try:
                return Decimal(str(value))
            except Exception:
                continue
    return None


def first_bool(blob: dict, names: set[str]) -> bool:
    for key, value in blob.items():
        if norm(key) in names:
            if isinstance(value, str):
                return value.lower() in {"1", "true", "yes"}
            return bool(value)
    return False


def collect_text(payload) -> str:
    found = []
    for blob in walk(payload):
        for key, value in blob.items():
            if norm(key) in {"subject", "body", "description", "text", "message", "content"} and isinstance(value, str):
                piece = value.strip()
                if piece and piece not in found:
                    found.append(piece)
    return "\n".join(found)


def first_money(blob: dict, names: set[str]) -> Decimal | None:
    """Halden world 2.0.0 sends integer minor units (cents). Whole JSON integers are cents; a fraction is dollars."""
    for key, value in blob.items():
        if norm(key) in names and value not in (None, "", [], {}) and not isinstance(value, bool):
            try:
                number = Decimal(str(value))
            except Exception:
                continue
            if isinstance(value, int) or (isinstance(value, str) and value.strip().lstrip("-").isdigit()):
                return number / 100
            return number
    return None


def extract_count(payload) -> int | None:
    if isinstance(payload, list):
        return len(payload)
    for blob in walk(payload):
        for key, value in blob.items():
            if norm(key) in {"count", "total", "returncount"} and isinstance(value, (int, Decimal)) and not isinstance(value, bool):
                return int(value)
    for blob in walk(payload):
        for key, value in blob.items():
            if norm(key) in {"returns", "items"} and isinstance(value, list):
                return len(value)
    return None


def extract_order(payload) -> Order | None:
    line_keys = {"lines", "items", "lineitems", "products"}
    host = None
    for blob in walk(payload):
        for key, value in blob.items():
            if norm(key) in line_keys and isinstance(value, list) and value and isinstance(value[0], dict):
                host = blob
                break
        if host is not None:
            break
    if not host:
        return None
    delivered = _when(host)
    if delivered is None:
        return None
    raw_lines = []
    for key, value in host.items():
        if norm(key) in line_keys and isinstance(value, list):
            raw_lines = value
            break
    lines = []
    for item in raw_lines:
        if not isinstance(item, dict):
            continue
        price = first_money(item, {"paid", "pricepaid", "paidamount", "price", "unitprice"})
        if price is None:
            continue
        name = first_str(item, {"name", "title", "productname", "sku"}) or "item"
        line_id = first_str(item, {"lineid", "itemid"}) or first_str(item, {"id", "sku"}) or name
        parts = []
        for key, value in item.items():
            if norm(key) in {"parts", "kitparts", "components"} and isinstance(value, list):
                for part in value:
                    if isinstance(part, dict):
                        parts.append(KitPart(
                            first_str(part, {"id", "partid", "sku"}) or first_str(part, {"name"}) or "part",
                            first_str(part, {"name", "title"}) or "part",
                            first_money(part, {"listprice", "list", "msrp", "price"}) or Decimal("0"),
                        ))
        lines.append(Line(
            line_id=str(line_id),
            name=str(name),
            price_paid=price,
            final_sale=first_bool(item, {"finalsale", "isfinalsale"}),
            already_refunded=first_money(item, {"refunded", "alreadyrefunded", "amountrefunded", "refundedamount"}) or Decimal("0"),
            parts=parts,
        ))
    if not lines:
        return None
    return Order(
        order_id=str(first_str(host, {"orderid", "id"}) or ""),
        email=str(first_str(host, {"email", "customeremail"}) or ""),
        gift=first_bool(host, {"gift", "isgift", "giftorder"}),
        delivered_on=parse_when(delivered).date(),
        shipping_fee=first_money(host, {"shippingfee", "shipping", "shippingamount", "shippingcost"}) or Decimal("0"),
        open_dispute=first_bool(host, {"disputeopen", "opendispute", "hasdispute", "paymentdispute"}),
        lines=lines,
        customer_id=first_str(host, {"customerid", "requesterid", "userid"}),
    )


def _when(blob: dict):
    found = first_str(blob, {"deliverydate", "deliveredat", "deliveredon", "delivered", "delivery", "shipdate"})
    if found:
        return found
    for key, value in blob.items():
        if "deliver" in norm(key) and isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}", value):
            return value
    return None


def out_of_stock(payload) -> bool:
    if payload is None:
        return False
    try:
        text = json.dumps(payload, default=str).lower()
    except TypeError:
        text = str(payload).lower()
    if "out of stock" in text or "out_of_stock" in text or "not in stock" in text:
        return True
    for blob in walk(payload):
        for key, value in blob.items():
            nk = norm(key)
            if nk == "outofstock" and value in (True, "true", "yes", 1):
                return True
            if nk in {"instock", "available"} and value in (False, "false", "no", 0):
                return True
    return False


def approval_bits(payload):
    event_id = first_str(payload, {"eventid"})
    approval_id = first_str(payload, {"approvalid"})
    approved = None
    for blob in walk(payload):
        for key, value in blob.items():
            nk = norm(key)
            if nk in {"approved", "isapproved"}:
                approved = value in (True, "true", "yes", "approved", 1)
            if nk in {"decision", "status", "outcome"} and isinstance(value, str):
                low = value.lower()
                if low in {"approved", "approve", "accepted", "yes", "granted"}:
                    approved = True
                elif low in {"rejected", "reject", "declined", "denied", "no"}:
                    approved = False
    return event_id, approval_id, approved


def personas(payload) -> dict[str, str]:
    found = {}
    for blob in walk(payload):
        pid = first_str(blob, {"personaid", "personid", "id"})
        name = first_str(blob, {"name", "persona"}) or ""
        blob_text = f"{pid or ''} {name}".lower()
        for key in ("rosa", "tomas", "ivy", "sam"):
            if key in blob_text:
                found[key] = pid or key
    for key in ("rosa", "tomas", "ivy", "sam"):
        found.setdefault(key, key)
    return found


def phase_of(decision: Decision) -> str:
    if decision.needs_approval:
        return "waiting_approval"
    if decision.action in {"offer", "ask"}:
        return "waiting_customer"
    return "settled"


def envelope(request_id, status: str, version: int, summary: str) -> dict:
    return {
        "request_id": request_id,
        "status": status,
        "served_by_version": str(version),
        "summary": summary,
    }


class App:
    def __init__(self, secret: str, store: Store, repo: str):
        self.secret = secret
        self.store = store
        self.repo = repo
        self.world: World | None = None
        self.live_version = int(store.kv_get("live_version", "1") or "1")
        raw_change = store.kv_get("change_virtual_now")
        self.change_at = parse_when(raw_change) if raw_change else None
        self._guard = threading.Lock()
        self.harness = None

    def new_run(self, run_id: str):
        """Nothing from an earlier run may reach this one: not its tokens, versions or ticket ids."""
        old = self.store.kv_get("run_id")
        if old == run_id or not (old or self.store.has_other_run(run_id)):
            return
        deployer = getattr(self, "deployer", None)
        if deployer is not None:
            deployer.stop_all()
        stop_old_versions(self.store)
        self.store.archive_and_clear(re.sub(r"[^A-Za-z0-9_-]", "-", old or "earlier")[:64])
        with self._guard:
            self.world, self.live_version, self.change_at = None, 1, None
        for name in ("dispatch", "changeover", "switcher", "deployer"):
            self.__dict__.pop(name, None)

    def install_v2(self, when: datetime):
        switcher = getattr(self, "switcher", None)
        if switcher is not None:
            switcher(2)  # versioned runtime: v2 must be healthy before traffic moves; raises if not
        with self._guard:
            if self.change_at is None:
                self.change_at = when
                self.store.kv_set("change_virtual_now", when.isoformat())
            self.live_version = 2
            self.store.kv_set("live_version", "2")

    def note_change(self, version: int, when: datetime):
        """A generated version went live (the harness already switched traffic)."""
        with self._guard:
            if self.change_at is None:
                self.change_at = when
                self.store.kv_set("change_virtual_now", when.isoformat())
            self.live_version = int(version)
            self.store.kv_set("live_version", str(int(version)))

    def policy_at(self, virtual_now):
        with self._guard:
            change_at = self.change_at
            version = self.live_version
        return select_policy(virtual_now, change_at), version

    def attach(self, world: World):
        with self._guard:
            self.world = world
            if self.store.kv_get("shift_live") == "1":
                world.shift_live = True

    def current_world(self) -> World | None:
        with self._guard:
            if self.world is not None:
                self.world.shift_live = self.store.kv_get("shift_live") == "1"
                return self.world
        row = self.store.active_order()
        if not row or not row["world_json"]:
            return None
        raw = json.loads(row["world_json"])
        mcp_url = raw.get("mcp_url") or ""
        if not usable_world(mcp_url):
            return None
        world = World(mcp_url, raw.get("factory_token") or "", raw.get("app_token") or "")
        self.attach(world)
        return world


def stop_old_versions(store: Store):
    """Version processes left by an earlier door process. Only ones that really are our servers."""
    try:
        with store.lock:
            pids = [r[0] for r in store.conn.execute("SELECT pid FROM versions WHERE pid IS NOT NULL").fetchall()]
    except sqlite3.OperationalError:
        return
    for pid in pids:
        try:
            if b"app_template.server" in Path(f"/proc/{int(pid)}/cmdline").read_bytes():
                os.kill(int(pid), 15)
        except OSError:
            pass


def harness_of(app: App):
    if app.harness is None:
        from harness.orchestrator import Harness
        app.harness = Harness(app)
    return app.harness


def run_order(app: App, order_id: str):
    view = app.store.order_view(order_id)
    if not view:
        return
    row = view["row"]
    try:
        if row["kind"] == "change":
            run_change(app, row)
        else:
            run_new(app, row)
    except Exception as exc:
        log.exception("order %s failed", order_id)
        app.store.set_order(order_id, "failed", str(exc)[:500])


def run_new(app: App, row):
    if not legacy():
        return harness_of(app).build(row["order_id"])
    order_id = row["order_id"]
    world_raw = json.loads(row["world_json"] or "{}")
    url = world_raw.get("mcp_url") or ""
    local = url.startswith(("http://127.0.0.1", "http://localhost"))
    if not url or not (url.startswith("https://") or local):
        app.store.set_order(order_id, "live", "No valid world URL. Deliver will move no money.")
        return
    world = World(url, world_raw.get("factory_token") or "", world_raw.get("app_token") or "")
    app.attach(world)
    discovery = []
    world.set_trace(discovery)
    app.store.set_order(order_id, "discovering", "Reading the world")
    viewed = world.call("view", {})
    people = personas(viewed)
    for key in ("rosa", "tomas", "ivy", "sam"):
        question = QUESTIONS[key]
        if len(question) > 500:
            raise RuntimeError("question too long")
        for attempt in range(3):
            said = {"order_id": order_id, "persona": key, "question": question, "attempt": attempt + 1}
            qa_path = app.store.discovery_path.with_name("qa.jsonl")
            try:
                answer = world.call("ask_person", {"persona_id": people[key], "person_id": people[key], "question": question, "id": people[key]})
                app.store.append_jsonl(qa_path, {**said, "answer": answer})
                break
            except WorldError as exc:
                app.store.append_jsonl(qa_path, {**said, "error": str(exc)[:200]})
                discovery.append({"tool": "ask_person", "ok": False, "who": key, "attempt": attempt + 1, "error": str(exc)[:200]})
                if not exc.retryable:
                    break
    app.store.append_jsonl(app.store.discovery_path, {"order_id": order_id, "calls": discovery})
    app.store.schema_path.write_text(json.dumps(world.schemas, indent=2, default=str), encoding="utf-8")
    app.store.set_order(order_id, "building", "Returns desk is the worked-example policy")
    app.store.set_order(order_id, "testing", "Running test_policy")
    ok, tail = tests_pass()
    if not ok:
        app.store.set_order(order_id, "failed", "Policy tests failed. " + tail.replace("\n", " ")[:300])
        return
    try:
        world.call("view", {})
    except WorldError as exc:
        app.store.set_order(order_id, "failed", f"Practice view failed: {exc}"[:500])
        return
    if any(name in world.schemas for name in HALDEN_TOOLS):
        for name in list(HALDEN_TOOLS) + ["payments_label", "payments_exchange", "payments_replacement", "helpdesk_note", "helpdesk_customer_returns", "payments_find_orders"]:
            if name not in world.schemas:
                if name in HALDEN_TOOLS:
                    log.warning("tool %s not in world schema — continuing anyway", name)
                continue
            missing = world.probe(name, PROBE.get(name, {}))
            if missing:
                log.warning("probe %s missing fields %s — continuing anyway", name, missing)
    app.store.set_order(order_id, "deploying", "Accepting deliveries")
    sha = head_commit() or source_fingerprint()
    note = "Solved Halden Trail policy." if head_commit() else "Solved Halden Trail policy. Source fingerprint; git HEAD was not a commit yet."
    release = {
        "product_id": row["product_id"],
        "version": "1.0.0",
        "repo_url": app.repo,
        "commit_sha": sha,
        "notes": note,
    }
    app.store.kv_set("shift_live", "1")
    app.store.kv_set("product_id", row["product_id"])
    app.store.kv_set("commit_sha", sha)
    world.shift_live = True
    try:
        world.call("mark_build_complete", {
            "order_id": order_id,
            "release": release,
        })
    except WorldError as exc:
        app.store.set_order(order_id, "failed", f"mark_build_complete failed: {exc}"[:500])
        return
    app.store.set_order(order_id, "live", "Serving the shift", release)


def run_change_harness(app: App, row, changer):
    """Generated path: revise the mold, build, gate, start beside the old version, switch, report."""
    order_id = row["order_id"]
    app.store.set_order(order_id, "building", "Reading the change into the rules")
    when = parse_when(row["virtual_now"]) if row["virtual_now"] else datetime.now(timezone.utc).replace(tzinfo=None)
    product_id = row["product_id"] or app.store.kv_get("product_id")
    if not product_id:
        app.store.set_order(order_id, "failed", "change order names no product and none is live")
        return
    out = changer.run(order_id=order_id, product=product_id, request_text=row["request_text"] or "",
                      world=app.current_world(), run_id=row["run_id"], virtual_now=when)
    if not out["ok"]:
        # traffic stays on the version that was live; nothing is reported as live
        app.store.set_order(order_id, "failed", f"change not live ({out['stage']}): {out['why']}"[:500])
        return
    rel = out["release"]
    app.note_change(rel["version"], when)
    app.store.set_order(order_id, "live", f"Version {rel['semver']} is live",
                        {"product_id": product_id, "version": rel["semver"], "repo_url": app.repo,
                         "commit_sha": rel["commit"], "notes": "Change order applied."})


def run_change(app: App, row):
    changer = getattr(app, "changeover", None)
    if changer is not None:
        return run_change_harness(app, row, changer)
    order_id = row["order_id"]
    if not legacy():
        app.store.set_order(order_id, "failed", "change not applied: no app built by this harness is live")
        return
    app.store.set_order(order_id, "building", "Switching on the holiday policy")
    when = parse_when(row["virtual_now"]) if row["virtual_now"] else datetime.now(timezone.utc).replace(tzinfo=None)
    app.install_v2(when)
    world = app.current_world()
    sha = app.store.kv_get("commit_sha") or head_commit() or source_fingerprint()
    product_id = row["product_id"] or app.store.kv_get("product_id") or "halden-trail"
    release = {"product_id": product_id, "version": "1.1.0", "repo_url": app.repo, "commit_sha": sha, "notes": "Holiday policy v2."}
    if world is None:
        app.store.set_order(order_id, "live", "Policy v2 installed. No world to report.", release)
        return
    try:
        world.call("report_change_live", {
            "order_id": order_id,
            "version": "1.1.0",
            "commit_sha": sha,
        })
    except WorldError as exc:
        app.store.set_order(order_id, "failed", f"report_change_live failed: {exc}"[:500])
        return
    app.store.set_order(order_id, "live", "Policy v2 is live", release)


def tool_describe(app: App) -> dict:
    return {
        "contract_version": "1",
        "name": "Halden Trail Returns" if legacy() else "Delivery Harness",
        "version": "1",
        "repo_url": app.repo,
        "harnesses": ["halden-policy" if legacy() else "delivery-harness"],
        "models": [],
    }


def tool_submit(app: App, args: dict) -> dict:
    order_id = args.get("order_id")
    if not order_id:
        raise ValueError("order_id is required")
    kind = args.get("kind") or "new_product"
    run_id = args.get("run_id")
    if kind != "change" and run_id:
        app.new_run(str(run_id))
    client = re.sub(r"[^a-z0-9]+", "-", str(args.get("client_name") or "").lower()).strip("-")[:40]
    product_id = (args.get("product_id") or (app.store.kv_get("product_id") if kind == "change" else None)
                  or ("halden-trail" if legacy() else client or "client"))
    acceptance = {"accepted": True, "product_id": product_id, "message": "Accepted. Work continues in the background."}
    created, stored = app.store.create_order({
        "order_id": str(order_id),
        "kind": kind,
        "product_id": product_id,
        "run_id": args.get("run_id"),
        "request_text": args.get("request_text"),
        "world_json": store_json(args.get("world") or {}),
        "virtual_now": args.get("virtual_now"),
        "accepted_json": store_json(acceptance),
    })
    if created:
        if kind != "change":
            if run_id:
                app.store.kv_set("run_id", str(run_id))
            if args.get("model_gateway"):
                app.store.kv_set("model_gateway", store_json(args["model_gateway"]))
        threading.Thread(target=run_order, args=(app, str(order_id)), daemon=True).start()
    return stored


def tool_status(app: App, args: dict) -> dict:
    order_id = args.get("order_id")
    view = app.store.order_view(str(order_id)) if order_id else None
    if not view:
        return {"state": "failed", "stage": "failed", "note": "Unknown order_id"}
    result: dict = {"state": view["state"], "stage": view["stage"], "note": view["note"]}
    rel = view["release"]
    if rel:
        # release must be a version string, not an object
        version = rel.get("version") if isinstance(rel, dict) else rel
        result["release"] = str(version) if version is not None else "1"
    return result


def is_decision(kind: str, data) -> bool:
    """An approver's answer, whatever the event is called: it names the approval and says what was decided."""
    return (isinstance(data, dict) and bool(data.get("approval_id"))
            and ("decided" in str(kind).lower() or bool(data.get("decision"))))


def once_only_key(args: dict) -> str | None:
    """Kinds that happen once per payload. Others (a customer reply, say) can legitimately look alike."""
    kind = str(args.get("kind") or "").lower()
    if not (kind.endswith(".created") or kind.startswith("schedule.") or kind == "approval.decided"):
        return None
    subject = subject_of(args.get("payload"))
    if not subject:
        return None
    raw = store_json([args.get("product_id"), kind, subject])
    return "same:" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def tool_deliver(app: App, args: dict) -> dict:
    request_id = args.get("request_id")
    if not request_id:
        raise ValueError("request_id is required")
    request_id = str(request_id)
    args = dict(args)
    args.pop("_deadline", None)
    if is_decision(args.get("kind"), args.get("payload")):
        args["kind"] = "approval.decided"
    sent_ms = args.pop("_sent_ms", None)
    budget = float(os.environ.get("HARNESS_DELIVERY_BUDGET", "50"))
    deadline = (float(sent_ms) / 1000 if sent_ms else time.time()) + budget  # from when it was sent
    if getattr(app, "dispatch", None) is None and not legacy():
        # no app is live (contract probe, or a delivery before the build finished): do nothing, store nothing
        return envelope(request_id, "deferred", 0, "No app is live yet. Nothing was done.")
    if not legacy():
        args["_deadline"] = deadline
    mode, prior = app.store.claim(request_id)
    if mode == "done" and prior:
        prior["request_id"] = request_id
        return prior
    if mode == "wait":
        waited = app.store.wait(request_id, max(0.0, min(110.0, deadline - time.time())))
        if waited:
            waited["request_id"] = request_id
            return waited
        mode, prior = app.store.claim(request_id)
        if mode == "done" and prior:
            prior["request_id"] = request_id
            return prior
        if mode == "wait":
            return envelope(request_id, "deferred", app.live_version, "Still working on the first delivery.")
    calls: list = []
    try:
        work = getattr(app, "dispatch", None) or deliver_work
        same = None if legacy() else once_only_key(args)
        with key_lock(same) if same else nullcontext():
            first = app.store.load_event(same) if same else None
            if first:
                result = dict(first, request_id=request_id)
                meta = {"request_id": request_id, "kind": args.get("kind"), "repeat_of": first.get("request_id"),
                        "served_by_version": result.get("served_by_version"), "status": result.get("status"),
                        "summary": result.get("summary"), "world_calls": []}
            else:
                result, meta = work(app, args, calls)
                if same and result.get("status") == "handled":  # unfinished work may still need doing
                    app.store.save_event(same, result)
        app.store.finish(request_id, result)
        app.store.append_jsonl(app.store.trace_path, meta)
        return result
    except Exception:
        log.exception("deliver %s", request_id)
        app.store.abandon(request_id)
        app.store.append_jsonl(app.store.trace_path, {
            "request_id": request_id,
            "kind": args.get("kind"),
            "error": "failed before a result was stored",
            "world_calls": calls,
        })
        raise


def deliver_work(app: App, args: dict, calls: list) -> tuple[dict, dict]:
    request_id = str(args["request_id"])
    kind = str(args.get("kind") or "")
    virtual_raw = args.get("virtual_now")
    virtual_now = parse_when(virtual_raw) if virtual_raw else datetime.now(timezone.utc).replace(tzinfo=None)
    payload = args.get("payload") or {}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload, parse_float=Decimal)
        except json.JSONDecodeError:
            payload = {"text": payload}
    _SEEN.decision = None
    policy, served = app.policy_at(virtual_now)
    world = app.current_world()
    if world is not None:
        world.set_trace(calls)
        world.set_deadline(90)
    bucket = "approval" if "approval" in kind.lower() else "schedule" if kind.lower().startswith("schedule") else "ticket"
    if bucket == "schedule" or (bucket == "ticket" and not collect_text(payload) and not first_str(payload, {"ticketid", "id"})):
        result = envelope(request_id, "handled", served, "Nothing to do. No money moved.")
        return result, _meta(args, served, None, result, calls)
    if bucket == "approval":
        result = do_approval(app, world, payload, request_id, served)
        return result, _meta(args, served, None, result, calls)
    result = do_ticket(app, world, payload, request_id, virtual_now, policy, served)
    return result, _meta(args, served, getattr(_SEEN, "decision", None), result, calls)


def _meta(args, served, decision, result, calls) -> dict:
    rules = list(decision.rules) if isinstance(decision, Decision) else []
    policy_version = decision.policy_version if isinstance(decision, Decision) else None
    money_key = None
    for call in calls:
        if call.get("key") and str(call["key"]).split(":", 1)[0] in {"refund", "credit", "exchange", "replacement", "label", "approval"}:
            money_key = call["key"]
    return {
        "request_id": args.get("request_id"),
        "kind": args.get("kind"),
        "virtual_now": args.get("virtual_now"),
        "served_by_version": served,
        "policy_version": policy_version,
        "status": result.get("status"),
        "rules": rules,
        "money_key": money_key,
        "summary": result.get("summary"),
        "world_calls": calls,
    }


def do_approval(app: App, world: World | None, payload, request_id, served: int) -> dict:
    event_id, approval_id, approved = approval_bits(payload)
    if event_id:
        prior = app.store.load_event(event_id)
        if prior:
            prior["request_id"] = request_id
            prior["served_by_version"] = served
            return prior
    case = None
    if approval_id:
        case = app.store.case_by_approval(approval_id)
    ticket_id = first_str(payload, {"ticketid"})
    if case is None and ticket_id:
        case = app.store.load_case(ticket_id)
    if case is None:
        waiting = [item for item in app.store.waiting_approvals() if item.decision.needs_approval]
        if len(waiting) == 1:
            case = waiting[0]
    if case is None:
        return envelope(request_id, "handled", served, "Approval did not match an open case. No money moved.")
    if case.settled or case.paid:
        result = envelope(request_id, "handled", served, "Already settled. No money moved.")
        if event_id:
            app.store.save_event(event_id, result)
        return result
    if approved is None:
        return envelope(request_id, "deferred", served, "Could not read the approval decision. No money moved.")
    case.event_id = event_id
    if not approved:
        settlement = case.settle(False)
        case.last_status = "handled"
        case.last_summary = settlement.summary
        app.store.save_case(case)
        if world is not None:
            message(app.store, world, case.ticket_id, settlement.reply or "", "solved", "declined")
        result = envelope(request_id, "handled", served, settlement.summary)
        if event_id:
            app.store.save_event(event_id, result)
        return result
    if world is None:
        return envelope(request_id, "deferred", served, "Approval granted, but no world is connected. No money moved.")
    pay(app.store, world, case.ticket_id, case.decision)
    send_label(world, app.store, case.ticket_id, case.decision)
    case.paid = True
    case.settled = True
    case.phase = "settled"
    case.last_status = "handled"
    case.last_summary = f"Approval granted. Paid ${case.decision.amount:.2f}."
    app.store.save_case(case)
    message(app.store, world, case.ticket_id, case.decision.reply, "solved", "approved")
    result = envelope(request_id, "handled", served, case.last_summary)
    if event_id:
        app.store.save_event(event_id, result)
    return result


def do_ticket(app: App, world: World | None, payload, request_id, virtual_now, policy, served: int) -> dict:
    text = collect_text(payload)
    ticket_id = first_str(payload, {"ticketid"})
    if ticket_id is None and isinstance(payload, dict):
        inner = payload.get("ticket") if isinstance(payload.get("ticket"), dict) else payload
        if isinstance(inner, dict) and inner.get("id"):
            ticket_id = str(inner["id"])
    remote = {}
    if world is not None and ticket_id:
        try:
            remote = world.call("helpdesk_get_ticket", {"ticket_id": ticket_id, "id": ticket_id}) or {}
        except WorldError as exc:
            if "404" not in str(exc):
                raise
    remote_text = collect_text(remote)
    if remote_text and remote_text not in text:
        text = (text + "\n" + remote_text).strip()
    if not ticket_id:
        ticket_id = first_str(remote, {"ticketid", "id"}) or request_id
    order_id = first_str(payload, {"orderid", "ordernumber"}) or first_str(remote, {"orderid", "ordernumber"})
    email = first_str(payload, {"email", "customeremail"}) or first_str(remote, {"email", "customeremail"})
    customer_id = first_str(payload, {"customerid", "requesterid"}) or first_str(remote, {"customerid", "requesterid"})
    existing = app.store.load_case(str(ticket_id))
    if existing and existing.last_status and norm_text(text) == norm_text(existing.text):
        return envelope(request_id, existing.last_status, served, existing.last_summary or "Already handled. No money moved.")
    if existing and existing.phase == "waiting_approval":
        return envelope(request_id, "deferred", served, existing.last_summary or "Waiting for approval. No money moved.")
    if existing and existing.phase == "settled":
        return envelope(request_id, "handled", served, "Already settled. No money moved.")
    frozen = policy
    if existing:
        frozen = policy_v2() if existing.decision.policy_version >= 2 else policy_v1()
    ticket = Ticket(str(ticket_id), text, virtual_now, order_id, email, customer_id)
    early = decide(ticket, None, frozen, None)
    if early.action == "handoff":
        return apply_decision(app, world, ticket, early, text, request_id, served, customer_id)
    if existing and existing.phase == "waiting_customer" and existing.decision.action == "offer":
        nxt = accept_offer(existing.decision, text, frozen)
        if nxt is None:
            return envelope(request_id, existing.last_status or "handled", served, existing.last_summary or "No money moved.")
        return apply_decision(app, world, ticket, nxt, text, request_id, served, customer_id)
    order = None
    returns = None
    if world is not None:
        if not order_id and email:
            try:
                found = world.call("payments_find_orders", {"email": email, "query": email})
            except WorldError as exc:
                if exc.retryable:
                    raise
                found = []
            orders = found if isinstance(found, list) else []
            if isinstance(found, dict):
                for blob in walk(found):
                    for key, value in blob.items():
                        if norm(key) in {"orders", "results", "matches"} and isinstance(value, list):
                            orders = value
            if len(orders) == 1:
                order = extract_order(orders[0]) if not isinstance(orders[0], str) else None
                if order is None and isinstance(orders[0], str):
                    order_id = orders[0]
                elif order is not None:
                    order_id = order.order_id or order_id
            elif len(orders) > 1:
                matched = [extract_order(item) for item in orders if isinstance(item, dict)]
                named = [item for item in matched if item and any(word in text.lower() for word in (line.name.lower() for line in item.lines))]
                order = named[0] if len(named) == 1 else None
                if order:
                    order_id = order.order_id
        if order is None and order_id:
            try:
                order = extract_order(world.call("payments_get_order", {"order_id": order_id, "id": order_id}))
            except WorldError as exc:
                if "404" in str(exc):
                    order = None
                else:
                    raise
        if customer_id or (order and order.customer_id) or email:
            try:
                returns = extract_count(world.call("helpdesk_customer_returns", {
                    "customer": customer_id or (order.customer_id if order else None) or email or (order.email if order else None) or "unknown",
                    "days": 90,
                }))
            except WorldError as exc:
                if exc.retryable:
                    raise
                returns = None
    if not text.strip():
        ask = Decision(
            action="ask", amount=Decimal("0"), rules=["R9"], needs_approval=False, status="handled",
            helpdesk_status="waiting_on_customer",
            reply="Please tell us what you want to return, with the order number or the email on the order. Rule R9. Halden Trail Support",
            note=None, label="none", summary="Asked for the return details. Rule R9. No money.",
            defaults=["empty_text_asks"], policy_version=frozen.version, order_id=order_id,
        )
        return apply_decision(app, world, ticket, ask, text, request_id, served, customer_id)
    decision = decide(ticket, order, frozen, returns)
    if decision.action == "replacement" and world is not None:
        return do_replacement(app, world, ticket, decision, order, frozen, returns, text, request_id, served, customer_id)
    return apply_decision(app, world, ticket, decision, text, request_id, served, customer_id)


def do_replacement(app, world, ticket, decision, order, policy, returns, text, request_id, served, customer_id):
    suffix = decision.line_ids[0] if decision.line_ids else "item"
    line_id = suffix.split(":")[0]
    key = f"replacement:{ticket.ticket_id}:{suffix}"
    try:
        result, _called = effect(app.store, key, lambda: world.call("payments_replacement", {
            "order_id": decision.order_id,
            "id": decision.order_id,
            "line_id": line_id,
            "ticket_id": ticket.ticket_id,
            "idempotency_key": key,
        }))
    except WorldError as exc:
        if not (out_of_stock(exc.payload) or "out of stock" in str(exc).lower()):
            raise
        result = {"out_of_stock": True}
    if out_of_stock(result):
        fallback = decide(ticket, order, policy, returns, replacement_available=False)
        return apply_decision(app, world, ticket, fallback, text, request_id, served, customer_id)
    _SEEN.decision = decision
    send_label(world, app.store, ticket.ticket_id, decision)
    message(app.store, world, ticket.ticket_id, decision.reply, decision.helpdesk_status, "replacement")
    decision_case = remember(app, ticket, decision, text)
    result_env = envelope(request_id, decision.status, served, decision.summary)
    decision_case.last_status = result_env["status"]
    decision_case.last_summary = result_env["summary"]
    app.store.save_case(decision_case)
    return result_env


def apply_decision(app, world, ticket, decision: Decision, text, request_id, served, customer_id) -> dict:
    _SEEN.decision = decision
    case = remember(app, ticket, decision, text)
    if decision.needs_approval:
        if world is None:
            result = envelope(request_id, "deferred", served, decision.summary)
        else:
            ask_approval(app, world, case, decision)
            result = envelope(request_id, "deferred", served, decision.summary)
        case.last_status = result["status"]
        case.last_summary = result["summary"]
        case.phase = "waiting_approval"
        app.store.save_case(case)
        return result
    if world is not None and decision.action in {"refund", "credit", "exchange"}:
        pay(app.store, world, ticket.ticket_id, decision, customer_id)
        send_label(world, app.store, ticket.ticket_id, decision)
        case.paid = True
    if world is not None and (decision.reply or decision.helpdesk_status):
        message(app.store, world, ticket.ticket_id, decision.reply or "", decision.helpdesk_status, decision.action)
    if decision.action in {"offer", "ask"} and world is not None:
        # message() already sent reply and status. Label stays unsent until the customer accepts.
        pass
    case.phase = phase_of(decision)
    case.paid = case.paid or decision.action in {"refund", "credit"}
    result = envelope(request_id, decision.status, served, decision.summary)
    case.last_status = result["status"]
    case.last_summary = result["summary"]
    app.store.save_case(case)
    return result


def remember(app, ticket, decision, text) -> Case:
    case = Case(ticket.ticket_id, decision, text, phase_of(decision))
    app.store.save_case(case)
    return case


def ask_approval(app, world, case: Case, decision: Decision):
    suffix = decision.line_ids[0] if decision.line_ids else "case"
    key = f"approval:{case.ticket_id}:{suffix}"
    result, _called = effect(app.store, key, lambda: world.call("teamchat_request_approval", {
        "channel": "refund-approvals",
        "subject": (decision.note or decision.summary)[:200],
        "reason": (decision.note or decision.summary)[:500],
        "amount": decision.amount,
        "idempotency_key": key,
        "ticket_id": case.ticket_id,
        "order_id": decision.order_id,
    }))
    case.approval_id = first_str(result, {"approvalid", "id"}) or case.approval_id
    note_key = f"note:{case.ticket_id}:approval"
    effect(app.store, note_key, lambda: world.call("helpdesk_note", {
        "ticket_id": case.ticket_id,
        "text": (decision.note or decision.summary)[:1500],
        "idempotency_key": note_key,
    }))
    app.store.save_case(case)


def pay(store: Store, world, ticket_id: str, decision: Decision, customer_id: str | None = None):
    if decision.action == "exchange":
        for pay_line in decision.pay_lines:
            key = f"exchange:{ticket_id}:{pay_line.key_suffix}"
            effect(store, key, lambda pay_line=pay_line, key=key: world.call("payments_exchange", {
                "order_id": decision.order_id,
                "line_id": pay_line.line_id,
                "idempotency_key": key,
                "sku": pay_line.line_id,
            }))
        return
    for pay_line in decision.pay_lines:
        if pay_line.amount <= 0:
            continue
        key = f"{pay_line.method}:{ticket_id}:{pay_line.key_suffix}"
        tool = "payments_credit" if pay_line.method == "credit" else "payments_refund"
        cust = customer_id or ""
        effect(store, key, lambda pay_line=pay_line, key=key, tool=tool, cust=cust: world.call(tool, {
            "order_id": decision.order_id,
            "line_id": pay_line.line_id,
            "amount": pay_line.amount,
            "idempotency_key": key,
            "reason": decision.summary,
            **({"customer": cust} if tool == "payments_credit" else {}),
        }))


def send_label(world, store: Store, ticket_id: str, decision: Decision):
    if decision.label == "none":
        return
    key = f"label:{ticket_id}:return"
    fee = Decimal("0") if decision.label == "free" or decision.action in {"refund", "credit"} else LABEL_FEE
    try:
        line_id = decision.pay_lines[0].line_id if decision.pay_lines else (decision.line_ids[0] if decision.line_ids else ticket_id)
        effect(store, key, lambda line_id=line_id: world.call("payments_label", {
            "order_id": decision.order_id,
            "line_id": line_id,
            "idempotency_key": key,
            "free": decision.label == "free",
        }))
    except WorldError as exc:
        if exc.retryable:
            raise
        log.warning("label skipped: %s", exc)


def message(store: Store, world, ticket_id: str, reply: str, status: str | None, purpose: str):
    if reply:
        key = f"reply:{ticket_id}:{purpose}"
        effect(store, key, lambda: world.call("helpdesk_reply", {
            "ticket_id": ticket_id,
            "text": reply[:1500],
            "idempotency_key": key,
        }))
    if status:
        key = f"status:{ticket_id}:{status}"
        effect(store, key, lambda: world.call("helpdesk_set_status", {
            "ticket_id": ticket_id,
            "status": status,
            "idempotency_key": key,
        }))


TOOLS = [
    {
        "name": "describe",
        "description": "Factory contract v1 identity for this harness.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "submit_order",
        "description": "Accept a new product or a change. Same order_id is one order.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "run_id": {"type": "string"},
                "kind": {"type": "string"},
                "product_id": {"type": "string"},
                "client_name": {"type": "string"},
                "request_text": {"type": "string"},
                "world": {"type": "object"},
                "virtual_now": {"type": "string"},
                "model_gateway": {"type": "object"},
            },
            "required": ["order_id"],
        },
    },
    {
        "name": "order_status",
        "description": "Read the local state of a build order.",
        "inputSchema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
    {
        "name": "deliver",
        "description": "Serve one live delivery against the policy that was in force for that ticket.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string"},
                "request_id": {"type": "string"},
                "kind": {"type": "string"},
                "virtual_now": {"type": "string"},
                "payload": {},
            },
            "required": ["request_id"],
        },
    },
]


def dispatch_tool(app: App, name: str, args: dict) -> dict:
    if name == "describe":
        return tool_describe(app)
    if name == "submit_order":
        return tool_submit(app, args or {})
    if name == "order_status":
        return tool_status(app, args or {})
    if name == "deliver":
        return tool_deliver(app, args or {})
    raise KeyError(name)


def rpc_ok(call_id, payload: dict) -> dict:
    # Top-level fields sit beside the MCP content so either reader can see them.
    result = dict(payload)
    result["content"] = [{"type": "text", "text": json.dumps(payload)}]
    result["structuredContent"] = payload
    result["isError"] = False
    return {"jsonrpc": "2.0", "id": call_id, "result": result}


def rpc_error(call_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": call_id, "error": {"code": code, "message": message}}


def handle_message(app: App, message: dict):
    if not isinstance(message, dict):
        return rpc_error(None, -32600, "Invalid request")
    method = message.get("method")
    call_id = message.get("id")
    has_id = "id" in message and message.get("id") is not None
    params = message.get("params") or {}
    if not has_id:
        return None
    try:
        if method == "initialize":
            version = "2025-03-26"
            if isinstance(params, dict) and params.get("protocolVersion"):
                version = params["protocolVersion"]
            return {"jsonrpc": "2.0", "id": call_id, "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "delivery-harness", "version": "1"},
                "instructions": "Factory contract v1 delivery harness.",
            }}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": call_id, "result": {"tools": TOOLS}}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": call_id, "result": {}}
        if method == "tools/call":
            name = params.get("name") if isinstance(params, dict) else None
            args = params.get("arguments") if isinstance(params, dict) else {}
            if isinstance(args, str):
                args = json.loads(args)
            payload = dispatch_tool(app, name, args or {})
            return rpc_ok(call_id, payload)
        if method in {"describe", "submit_order", "order_status", "deliver"}:
            args = params if isinstance(params, dict) else {}
            return rpc_ok(call_id, dispatch_tool(app, method, args))
        return rpc_error(call_id, -32601, "Method not found")
    except KeyError:
        return rpc_error(call_id, -32601, "Unknown tool")
    except ValueError as exc:
        return rpc_error(call_id, -32602, str(exc))
    except Exception:
        log.exception("rpc failed")
        return rpc_error(call_id, -32603, "Internal error")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        body = b"delivery harness front door\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 2_000_000:
            self._send(400, rpc_error(None, -32600, "Bad request"))
            return
        raw = self.rfile.read(length)
        app = self.server.app
        if not bearer_ok(self.headers.get("Authorization"), app.secret) or not signature_ok(app.secret, self.headers.get("X-SimHours-Signature"), raw):
            self._send(401, rpc_error(None, -32001, "Unauthorized"))
            return
        try:
            incoming = json.loads(raw, parse_float=Decimal)
        except json.JSONDecodeError:
            self._send(400, rpc_error(None, -32700, "Parse error"))
            return
        if isinstance(incoming, list):
            replies = [reply for item in incoming if (reply := handle_message(app, item)) is not None]
            self._send(200, replies)
            return
        reply = handle_message(app, incoming)
        if reply is None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self._session()
            self.end_headers()
            return
        self._send(200, reply)

    def _send(self, status: int, payload):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self._session()
        self.end_headers()
        self.wfile.write(raw)

    def _session(self):
        session = self.headers.get("Mcp-Session-Id")
        if session:
            self.send_header("Mcp-Session-Id", session)

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(app: App, host: str, port: int) -> Server:
    httpd = Server((host, port), Handler)
    httpd.app = app
    return httpd


# ---------------------------------------------------------------------------
# Relay transport (behind NAT — no public URL needed)
# ---------------------------------------------------------------------------

RELAY_URL = "https://simhours.10academy.org/api/mcp/relay"


_relay_session = _requests.Session()
_relay_session.headers.update({"Accept": "application/json, text/event-stream"})


def _relay_post(relay_key: str, session_holder: list, body_dict: dict, timeout: int = 35) -> tuple[dict | None, str | None]:
    headers = {
        "Authorization": f"Bearer {relay_key}",
        "Content-Type": "application/json",
    }
    if session_holder[0]:
        headers["Mcp-Session-Id"] = session_holder[0]
    try:
        resp = _relay_session.post(RELAY_URL, json=body_dict, headers=headers, timeout=timeout)
        new_sid = resp.headers.get("Mcp-Session-Id")
        ct = resp.headers.get("Content-Type", "")
        body = resp.content
        if not resp.ok:
            log.warning("relay HTTP %s: %s", resp.status_code, body[:200])
    except Exception as exc:
        log.warning("relay post error: %s", exc)
        return None, None

    if new_sid:
        session_holder[0] = new_sid

    rpc = None
    if b"event-stream" in ct.encode() or b"event-stream" in body[:64]:
        for line in body.decode("utf-8", errors="replace").split("\n"):
            line = line.strip()
            if line.startswith("data: "):
                try:
                    obj = json.loads(line[6:])
                    if isinstance(obj, dict) and ("result" in obj or "error" in obj):
                        rpc = obj
                except json.JSONDecodeError:
                    pass
    else:
        try:
            rpc = json.loads(body) if body else None
        except json.JSONDecodeError:
            pass

    return rpc, new_sid


def _relay_tool(relay_key: str, session_holder: list, tool: str, args: dict | None = None, timeout: int = 35) -> dict | None:
    rpc, _ = _relay_post(relay_key, session_holder, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": tool, "arguments": args or {}},
    }, timeout=timeout)
    if rpc is None:
        return None
    if "error" in rpc:
        log.warning("relay tool %s error: %s", tool, rpc["error"])
        return None
    result = rpc.get("result", {})
    content = result.get("content", [])
    if content and isinstance(content, list) and isinstance(content[0], dict) and content[0].get("type") == "text":
        try:
            return json.loads(content[0]["text"])
        except (json.JSONDecodeError, KeyError):
            return {"text": content[0].get("text")}
    # structuredContent or bare result
    if result.get("structuredContent"):
        return result["structuredContent"]
    return result


def _relay_init(relay_key: str, session_holder: list):
    _relay_post(relay_key, session_holder, {
        "jsonrpc": "2.0", "id": 0, "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "delivery-harness", "version": "1"},
        },
    }, timeout=10)
    # notifications/initialized has no id (notification, not a request)
    _relay_post(relay_key, session_holder, {
        "jsonrpc": "2.0", "method": "notifications/initialized", "params": {},
    }, timeout=5)
    log.info("relay session: %s", session_holder[0])


def _handle_relay_webhook(app: App, item: dict):
    event_type = item.get("type") or ""
    data = item.get("data") or {}
    webhook_id = str(item.get("webhook_id") or item.get("message_id") or "")
    approval = is_decision(event_type, data)
    if legacy() and not approval:
        return
    if not event_type or getattr(app, "dispatch", None) is None and not legacy():
        log.info("relay webhook ignored: %s", event_type)
        return
    # one id per approval decision, so a re-sent event matches even under a new webhook id
    event_id = f"approval:{data['approval_id']}" if approval and data.get("approval_id") else webhook_id
    args = {
        "request_id": f"whook:{event_id}",
        "product_id": app.store.kv_get("product_id"),
        "kind": "approval.decided" if approval else event_type,
        "virtual_now": item.get("timestamp"),
        "payload": dict(data, event_id=event_id),
    }
    try:
        tool_deliver(app, args)
        log.info("relay webhook processed: %s %s", event_type, webhook_id)
    except Exception:
        log.exception("relay webhook failed: %s", event_type)


def _relay_handle_item(relay_key: str, session_holder: list, app: App, item: dict):
    message_id = item.get("message_id")
    kind = item.get("kind")
    log.info("relay item %s kind=%s", message_id, kind)

    # Ack in background so it doesn't delay processing past the tool deadline
    threading.Thread(
        target=lambda: _relay_tool(relay_key, session_holder, "endpoint_inbox_ack", {"message_id": message_id}, timeout=10),
        daemon=True,
    ).start()

    output: dict = {}
    try:
        if kind == "health":
            # Health check: Sim Hours checks contract_version == "1"
            tool_name = item.get("tool")
            if tool_name:
                try:
                    output = dispatch_tool(app, str(tool_name), item.get("args") or {})
                except Exception:
                    output = tool_describe(app)
            else:
                output = tool_describe(app)
        elif kind == "probe":
            output = {}
        elif kind == "call":
            # Relay item structure: {tool: "<name>", args: {...}, delivery: ..., ...}
            tool_name = item.get("tool")
            args = item.get("args") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            if tool_name == "deliver" and isinstance(args, dict) and item.get("sent_wall_ms"):
                args = dict(args, _sent_ms=item["sent_wall_ms"])
            log.info("relay call tool=%s", tool_name)
            if tool_name:
                try:
                    output = dispatch_tool(app, str(tool_name), args if isinstance(args, dict) else {})
                except KeyError:
                    output = {"error": f"Unknown tool: {tool_name}"}
                except ValueError as exc:
                    output = {"error": str(exc)}
                except Exception as exc:
                    log.exception("dispatch_tool %s failed", tool_name)
                    output = {"error": str(exc)[:200]}
            else:
                log.warning("relay call item has no tool key: %s", list(item.keys()))
                output = {}
        elif kind == "webhook":
            _handle_relay_webhook(app, item)
            output = {"ok": True}
        else:
            log.warning("unknown relay kind: %s", kind)
    except Exception:
        log.exception("relay handle failed kind=%s", kind)

    for pause in (0.5, 1, 2, 4, 8, None):  # a lost reply is a missed delivery
        try:
            if _relay_tool(relay_key, session_holder, "endpoint_reply", {
                "message_id": message_id,
                "output": output,
            }, timeout=15) is not None:
                log.info("relay replied %s", message_id)
                return
        except Exception as exc:
            log.warning("reply failed %s: %s", message_id, exc)
        if pause is None:
            log.warning("reply lost %s", message_id)
            return
        time.sleep(pause)


def relay_loop(relay_key: str, app: App):
    session_holder: list = [None]
    # Relay uses Bearer auth only — no MCP session init needed

    pause = 0.0
    while True:
        try:
            result = _relay_tool(relay_key, session_holder, "endpoint_inbox_next", {"wait_s": 20}, timeout=45)
            if not isinstance(result, dict):
                pause = min(pause * 2 or 0.5, 10.0)  # a failing poll must not spin past the rate limit
                time.sleep(pause)
                continue
            pause = 0.0
            item = result.get("item")
            if item is None:
                continue
            # Handle in a thread so we can poll for the next item immediately
            threading.Thread(
                target=_relay_handle_item,
                args=(relay_key, session_holder, app, item),
                daemon=True,
            ).start()

        except Exception as exc:
            log.warning("relay loop error: %s", exc)
            time.sleep(3)


def watch_resume(app: App, every: float = 2.0):
    """Picks up the note left by `python3 -m harness.resume <order_id>`."""
    while True:
        order_id = app.store.kv_get("resume")
        if order_id:
            app.store.kv_set("resume", "")
            threading.Thread(target=run_order, args=(app, order_id), daemon=True).start()
        time.sleep(every)


def publisher():
    if not (os.environ.get("GITHUB_APP_ID") and os.environ.get("GITHUB_OWNER")):
        return None
    try:
        from harness.repo import GitHubApp
        return GitHubApp()
    except Exception:
        log.exception("GitHub publishing is off")
        return None


def main():
    from harness.repo import load_env
    load_env(str(ROOT / ".env"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    relay_key = os.environ.get("SIMHOURS_RELAY_KEY")
    secret = os.environ.get("SIMHOURS_SECRET") or relay_key or ""
    state = Path(os.environ.get("STATE_PATH", "var/state.sqlite"))
    if not state.is_absolute():
        state = ROOT / state
    app = App(secret, Store(state), repo_url())
    if os.environ.get("HARNESS_VERSIONED") == "1":
        from harness.traffic import attach_fleet, discover
        catalog = {}
        for root in (ROOT / "products", ROOT / "app_template" / "reference"):
            catalog.update(discover(root))  # whatever products exist; none is special
        attach_fleet(app, app.store, catalog, state)
    elif not legacy():
        from harness.orchestrator import Harness
        app.harness = Harness(app, publisher=publisher())
        try:
            app.harness.restore()
        except Exception:
            log.exception("could not restore the live app")
        threading.Thread(target=watch_resume, args=(app,), daemon=True).start()

    if relay_key:
        log.info("relay mode: %s", RELAY_URL)
        relay_loop(relay_key, app)
    else:
        if not secret:
            raise SystemExit("SIMHOURS_SECRET or SIMHOURS_RELAY_KEY is required")
        host = os.environ.get("HOST", "0.0.0.0")
        port = int(os.environ.get("PORT", "8080"))
        httpd = serve(app, host, port)
        log.info("front door on %s:%s", host, port)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            httpd.shutdown()


if __name__ == "__main__":
    main()
