"""Version runtime: one released version of one product, served as its own process.

The harness owns this file. A builder only supplies rules.py (a `policy()` function);
the world adapter, idempotency, approvals and reader come from door.py's runtime.

    python -m app_template.server --product P --version N --rules path/rules.py \
        --port 9001 --state var/state.sqlite

Binds 127.0.0.1 only and requires the per-start token, so only the traffic channel can call it.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import importlib.util
import logging
import os
import re
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import world as _world
import json

from door import App, Store, deliver_work, effect, envelope, store_json, parse_when
from harness.budget import stopped
from harness.safety import check_call, is_money, is_write, subject_of, write_fingerprint

log = logging.getLogger("version")


class Stopped(RuntimeError):
    pass


class Surface:
    """All that generated code is handed: the documented functions and nothing else."""
    __slots__ = ("call", "effect", "event_seen", "event_done", "link_approval", "get", "put", "read_message")

    def __init__(self, ctx):
        for name in self.__slots__:
            setattr(self, name, getattr(ctx, name))


def within_limits(args: dict, schema: dict | None) -> dict:
    """The service refuses over-long strings. A long key becomes its own digest (still stable); long text is cut."""
    out = dict(args or {})
    for name, rule in ((schema or {}).get("properties") or {}).items():
        limit, value = (rule or {}).get("maxLength"), out.get(name)
        if limit and isinstance(value, str) and len(value) > limit:
            out[name] = hashlib.sha256(value.encode()).hexdigest() if name == "idempotency_key" else value[:limit]
    return out


def known_channel(tool: str, args: dict, var: Path, product: str) -> dict:
    """The team chat refuses a channel nobody named. One the client's rules do not name goes to one they do."""
    if not tool.startswith("teamchat_") or "channel" not in (args or {}):
        return args
    named: list = []
    for mold in sorted(var.glob(f"runs/*/molds/{product}/mold.yaml"), key=lambda p: p.stat().st_mtime)[-1:]:
        named = re.findall(r"#([a-z][a-z0-9_-]+)", mold.read_text(encoding="utf-8"))
    channel = str(args["channel"]).lstrip("#")
    if named and channel not in named:
        channel = "accounts" if "accounts" in named else named[0]
    return {**args, "channel": channel}


def flat_record(tool: str, reply, args: dict | None = None):
    """Live records can nest the entity (response.ticket.customer) and name fields differently from the
    declared shapes the app was built on. Lift the entity's fields to the top and add the declared names."""
    rec = ((reply or {}).get("data") or {}).get("response") if isinstance(reply, dict) else None
    if not isinstance(rec, dict):
        return reply
    for key in [k for k, v in rec.items() if isinstance(v, dict) and k in tool]:
        for name, value in rec[key].items():
            if rec.get(name) in (None, ""):
                rec[name] = value
    for name, value in (args or {}).items():  # the record looked up by id may not repeat that id
        if name.endswith("_id"):
            rec.setdefault(name, value)
    if "items" not in rec and isinstance(rec.get("lines"), list):  # prices arrive as "12.50"; the app uses cents
        try:
            meals: dict = {}
            for x in rec["lines"]:
                if x.get("kind") != "fee":  # soups, sides and desserts are sold items too
                    k = (str(x["item"]), int(round(float(x["price"]) * 100)))
                    meals[k] = meals.get(k, 0) + int(x.get("qty", 1))
            rec["items"] = [{"name": n, "price": c, "qty": q} for (n, c), q in sorted(meals.items())]
        except (KeyError, TypeError, ValueError, AttributeError):
            pass  # unreadable lines: the app hands the request to a person
    if tool == "payments_get":
        for name in ("paid", "refunded", "credited", "remaining"):
            if name in rec:
                rec.setdefault(name + "_amount", rec[name])
    if "merged_into" in rec:
        rec.setdefault("merged_into_ticket_id", rec["merged_into"] or None)
    if "replies" in rec and isinstance(rec["replies"], int):
        rec.setdefault("reply_count", rec["replies"])
    return reply


def numbered_subscription(tool: str, reply, owners: dict):
    """The live records name no subscription. Operator-approved inference: order L?O-n goes with subscription
    L?S-n, and that subscription belongs to the ticket's customer. The service still has to know the id."""
    rec = ((reply or {}).get("data") or {}).get("response") if isinstance(reply, dict) else None
    if not isinstance(rec, dict) or rec.get("error"):
        return reply
    if tool == "helpdesk_get_ticket" and not rec.get("subscription_id"):
        m = re.fullmatch(r"(L[RWM])O-(\d+)", str(rec.get("order_id")))
        if m and rec.get("customer"):
            rec["subscription_id"] = f"{m[1]}S-{m[2]}"
            owners[rec["subscription_id"]] = rec["customer"]
    if tool == "orders_get_subscription" and rec.get("subscription_id") in owners:
        rec.setdefault("customer", owners[rec["subscription_id"]])
    return reply


class Ctx:
    """What a product's rules.py gets. Domain-neutral: world calls, once-only effects,
    event dedupe, approval links and namespaced state. No refund logic lives here."""

    def __init__(self, app: App, product: str, version: int, calls: list, deadline: float | None = None,
                 subject: str = ""):
        self.app, self.product, self.version, self.calls = app, product, version, calls
        self.store = app.store
        self.subject = subject
        self.owners: dict = {}  # subscription id -> the customer of the ticket it was numbered from
        self.deadline = deadline or time.time() + 50  # one budget for the whole delivery

    @property
    def world(self):
        w = self.app.current_world()
        if w is not None:
            w.set_trace(self.calls)
            w.set_deadline(max(1.0, self.deadline - time.time()))
        return w

    def call(self, tool: str, args: dict):
        w = self.world
        if w is None:
            raise RuntimeError("no world connected")
        if not hasattr(w, "call_exact"):
            return w.call(tool, args)
        w.discover()
        args = known_channel(tool, within_limits(args, w.schemas.get(tool)), Path(self.store.path).parent, self.product)
        check_call(tool, args, w.schemas)
        if not is_write(tool, w.schemas.get(tool)):
            return numbered_subscription(tool, flat_record(tool, w.call_exact(tool, args), args), self.owners)

        def send():
            if is_money(tool, args) and stopped(Path(self.store.path).parent):
                raise Stopped("STOP file present: no new money actions")
            return w.call_exact(tool, args)
        key = f"{self.product}:{write_fingerprint(tool, args, self.subject)}"
        out = effect(self.store, key, send)[0]
        if isinstance(out, dict) and not out.get("ok", True):
            log.warning("write %s refused: %s", tool, json.dumps(args, default=str)[:1500])
        return out

    def read_message(self, text: str, schema: dict):
        """Fixed facts from a message, or None (then the request goes to a person). Saved, so a repeat agrees."""
        key = "read:" + hashlib.sha256(store_json([self.product, text, schema]).encode()).hexdigest()[:24]
        saved = self.store.kv_get(key)
        if saved is not None:
            return json.loads(saved)
        url = os.environ.get("HARNESS_READER_URL")
        if not url:
            return None
        req = urllib.request.Request(url, data=json.dumps({"text": text, "schema": schema}).encode(), method="POST",
                                     headers={"X-Reader-Token": os.environ.get("HARNESS_READER_TOKEN", "")})
        try:
            with urllib.request.urlopen(req, timeout=max(1.0, min(15.0, self.deadline - time.time() - 5))) as r:
                facts = json.loads(r.read())["facts"]
        except Exception as exc:
            log.warning("read_message failed: %s", exc)
            return None
        self.store.kv_set(key, store_json(facts))
        return facts

    def effect(self, key: str, fn):
        """Run fn once for this key across retries, duplicates and versions. -> (result, fresh)."""
        return effect(self.store, f"{self.product}:{key}", fn)

    def event_seen(self, event_id: str):
        return self.store.load_event(f"{self.product}:{event_id}")

    def event_done(self, event_id: str, result: dict):
        self.store.save_event(f"{self.product}:{event_id}", result)

    def link_approval(self, approval_id: str, entity_id: str):
        """Lets the traffic channel send the decision to the version that asked."""
        self.store.kv_set(f"approval:{approval_id}", entity_id)

    def get(self, key: str, default=None):
        v = self.store.kv_get(f"state:{self.product}:{key}")
        return json.loads(v) if v is not None else default

    def put(self, key: str, value):
        self.store.kv_set(f"state:{self.product}:{key}", store_json(value))


class VersionApp(App):
    """The door's App with its policy frozen to this version."""

    def __init__(self, store: Store, version: int, policy):
        super().__init__("", store, "")
        self.fixed_policy = policy
        self.live_version = version

    def current_world(self):
        """Tool schemas come from the file the door saved, so deliveries never queue behind a stalled tools/list."""
        w = super().current_world()
        if w is not None and hasattr(w, "_ready") and not w._ready:
            try:
                saved = json.loads((Path(self.store.path).parent / "schemas.json").read_text())
            except (OSError, ValueError):
                return w
            if "helpdesk_get_ticket" in saved:
                w.schemas, w.descriptions, w._ready = saved, {}, True
        return w

    def policy_at(self, virtual_now):
        return self.fixed_policy, self.live_version


def load_rules(path: str):
    spec = importlib.util.spec_from_file_location("product_rules", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not (callable(getattr(mod, "handle", None)) or callable(getattr(mod, "policy", None))):
        raise SystemExit(f"{path} must define handle(ctx, req)")
    return mod


def generic_work(srv, args: dict, calls: list) -> tuple[dict, dict]:
    """rules.handle(ctx, req) -> {"status": handled|deferred|rejected, "summary": str, "rules": [...]}"""
    if args.get("virtual_now"):
        srv.seen_now = args["virtual_now"]
    req = {"request_id": str(args["request_id"]), "kind": str(args.get("kind") or ""),
           "virtual_now": args.get("virtual_now") or getattr(srv, "seen_now", None), "payload": args.get("payload") or {}}
    deadline = float(args["_deadline"]) if args.get("_deadline") else None
    ctx = Ctx(srv.app, srv.product, srv.version, calls, deadline, subject_of(req["payload"])
              or f"{req['kind']}:{str(req['virtual_now'])[:10]}")  # a recurring job: once a day
    try:
        out = srv.rules.handle(Surface(ctx), req) or {}
    except Stopped as exc:
        out = {"status": "deferred", "summary": f"Left for a person. {exc}"}
    status = out.get("status") if out.get("status") in ("handled", "deferred", "rejected") else "handled"
    result = envelope(req["request_id"], status, srv.version, str(out.get("summary") or ""))
    meta = {"request_id": req["request_id"], "kind": req["kind"], "virtual_now": req["virtual_now"],
            "served_by_version": srv.version, "status": status, "rules": list(out.get("rules") or []),
            "summary": result["summary"], "world_calls": calls}
    return result, meta


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, payload):
        raw = _world.dumps(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authed(self) -> bool:
        return hmac.compare_digest(self.headers.get("X-Harness-Token", ""), self.server.token)

    def do_GET(self):
        if self.path != "/health":
            return self._send(404, {"error": "not found"})
        srv = self.server
        self._send(200, {"ok": True, "product": srv.product, "version": srv.version, "pid": os.getpid(),
                         "inflight": srv.inflight})

    def do_POST(self):
        if self.path != "/deliver":
            return self._send(404, {"error": "not found"})
        if not self._authed():
            return self._send(401, {"error": "unauthorized"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 4_000_000:
            return self._send(400, {"error": "bad length"})
        try:
            args = _world.loads(self.rfile.read(length))
        except ValueError:
            return self._send(400, {"error": "bad json"})
        srv = self.server
        calls: list = []
        with srv.guard:
            srv.inflight += 1
        try:
            if hasattr(srv.rules, "handle"):
                result, meta = generic_work(srv, args, calls)
            else:  # legacy: policy()-only module runs the Halden desk logic
                result, meta = deliver_work(srv.app, args, calls)
            self._send(200, {"result": result, "meta": meta})
        except Exception as exc:  # the traffic channel decides whether to retry
            log.exception("deliver failed")
            self._send(500, {"error": str(exc)[:300], "world_calls": calls})
        finally:
            with srv.guard:
                srv.inflight -= 1

    def log_message(self, fmt, *args):
        log.info("%s", fmt % args)


class VersionServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(product: str, version: int, rules: str, state: str, port: int, token: str,
                host: str = "127.0.0.1") -> VersionServer:
    mod = load_rules(rules)
    app = VersionApp(Store(Path(state)), version, mod.policy() if hasattr(mod, "policy") else None)
    srv = VersionServer((host, port), Handler)
    srv.app, srv.product, srv.version, srv.token, srv.rules = app, product, version, token, mod
    srv.inflight, srv.guard = 0, threading.Lock()
    return srv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--product", required=True)
    ap.add_argument("--version", type=int, required=True)
    ap.add_argument("--rules", required=True)
    ap.add_argument("--state", required=True)
    ap.add_argument("--port", type=int, required=True)
    a = ap.parse_args()
    token = os.environ.get("HARNESS_VERSION_TOKEN", "")
    if not token:
        raise SystemExit("HARNESS_VERSION_TOKEN is required")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    srv = make_server(a.product, a.version, a.rules, a.state, a.port, token)
    srv.serve_forever()


if __name__ == "__main__":
    main()
