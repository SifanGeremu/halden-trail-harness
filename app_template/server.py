"""Version runtime: one released version of one product, served as its own process.

The harness owns this file. A builder only supplies rules.py (a `policy()` function);
the world adapter, idempotency, approvals and reader come from door.py's runtime.

    python -m app_template.server --product P --version N --rules path/rules.py \
        --port 9001 --state var/state.sqlite

Binds 127.0.0.1 only and requires the per-start token, so only the traffic channel can call it.
"""
from __future__ import annotations

import argparse
import hmac
import importlib.util
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import world as _world
import json

from door import App, Store, deliver_work, effect, envelope, store_json, parse_when

log = logging.getLogger("version")


class Ctx:
    """What a product's rules.py gets. Domain-neutral: world calls, once-only effects,
    event dedupe, approval links and namespaced state. No refund logic lives here."""

    def __init__(self, app: App, product: str, version: int, calls: list):
        self.app, self.product, self.version, self.calls = app, product, version, calls
        self.store = app.store

    @property
    def world(self):
        w = self.app.current_world()
        if w is not None:
            w.set_trace(self.calls)
            w.set_deadline(90)
        return w

    def call(self, tool: str, args: dict):
        w = self.world
        if w is None:
            raise RuntimeError("no world connected")
        return w.call(tool, args)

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
    req = {"request_id": str(args["request_id"]), "kind": str(args.get("kind") or ""),
           "virtual_now": args.get("virtual_now"), "payload": args.get("payload") or {}}
    ctx = Ctx(srv.app, srv.product, srv.version, calls)
    out = srv.rules.handle(ctx, req) or {}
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
