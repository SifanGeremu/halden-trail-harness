"""Fault injection for the world. Product-neutral: it knows tools and idempotency keys, nothing else.

MemWorld is a `World` whose transport is an in-memory backend, so the real retry loop, the real
Ctx and the real effect() run against it. It models what the Sim Hours world promises:

  * a write that carries an idempotency key happens once; a repeat with the same key returns
    the first answer and does not happen again
  * a write is counted in `executed` (the ground truth tests check money against)

Faults are scripted per tool and consumed in order:

  "503"        the call fails before it runs; the client may retry
  "lost_reply" the call RUNS, then the reply is lost (retryable error): the dangerous one for money
  "timeout"    same as 503 but reported as a timeout
  "slow:<s>"   the call runs after a delay of <s> seconds
  "fatal"      a non-retryable error (HTTP 400 style)
"""
from __future__ import annotations

import re
import threading
import time
from collections import defaultdict, deque

from world import World, WorldError

READ = re.compile(r"(^|_)(get|find|list|read|search|view|fetch)(_|$)")


class MemWorld(World):
    def __init__(self, responses: dict | None = None):
        super().__init__("http://mem.invalid/mcp", "factory", "app")
        self.responses = dict(responses or {})      # tool -> value, or callable(args) -> value
        self.faults: dict[str, deque] = defaultdict(deque)
        self.executed: list[dict] = []              # every write that really happened
        self.attempts: dict[str, int] = defaultdict(int)
        self._by_key: dict[str, object] = {}
        self._mem = threading.RLock()
        self.shift_live = True
        self._ready = True
        self._opened = {"factory", "app"}

    # -- scripting ---------------------------------------------------------
    def inject(self, tool: str, *faults: str) -> "MemWorld":
        with self._mem:
            self.faults[tool].extend(faults)
        return self

    def writes(self, tool: str | None = None) -> list[dict]:
        return [w for w in self.executed if tool is None or w["tool"] == tool]

    # -- transport ---------------------------------------------------------
    def _rpc(self, method, params, notify=False, token=None):
        if method != "tools/call":
            return None
        tool, args = params["name"], params.get("arguments") or {}
        with self._mem:
            self.attempts[tool] += 1
            fault = self.faults[tool].popleft() if self.faults[tool] else None
        if fault in ("503", "timeout"):
            raise WorldError("HTTP 503" if fault == "503" else "timed out", retryable=True)
        if fault == "fatal":
            raise WorldError("HTTP 400", retryable=False)
        if fault and fault.startswith("slow:"):
            time.sleep(float(fault.split(":", 1)[1]))
        value = self._run(tool, args)
        if fault == "lost_reply":
            raise WorldError("connection reset by peer", retryable=True)
        return {"content": [{"type": "text", "text": _json(value)}], "structuredContent": value}

    def _run(self, tool: str, args: dict):
        with self._mem:
            key = args.get("idempotency_key") or args.get("idempotencyKey")
            if key and key in self._by_key:
                return self._by_key[key]
            resp = self.responses.get(tool, {"ok": True})
            value = resp(args) if callable(resp) else resp
            if not READ.search(tool):
                self.executed.append({"tool": tool, "args": dict(args), "key": key})
                if key:
                    self._by_key[key] = value
            return value


def _json(value) -> str:
    import json
    return json.dumps(value, default=str)


class FakeSimHours:
    """Sim Hours on 127.0.0.1 for rehearsals: MCP over HTTP, a practice copy and a live copy of the
    client's services (each a MemWorld, so faults and idempotency behave as above), the people to
    interview, and the release calls. Knows no client: everything comes from `client`:
    {"people": [...], "answers": {id: str}, "policy": {page: text}, "tools": {name: inputSchema},
     "responses": {name: value | callable(args)}}"""

    FACTORY = ("view", "ask_person", "practice_reset", "mark_build_complete", "report_change_live")

    def __init__(self, client: dict):
        import json
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.client = client
        self.practice, self.live = MemWorld(client["responses"]), MemWorld(client["responses"])
        self.asked: list = []
        self.releases: list = []
        self.resets = 0
        sim = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                msg = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                token = self.headers.get("Authorization", "").partition(" ")[2]
                status, body = 200, {"jsonrpc": "2.0", "id": msg.get("id"), "result": {}}
                if msg.get("method") == "tools/list":
                    names = list(sim.client["tools"]) + list(sim.FACTORY) + ["policy_list", "policy_read"]
                    schemas = dict(sim.client["tools"], policy_read={"type": "object", "required": ["page_id"],
                                                                    "properties": {"page_id": {"type": "string"}}})
                    body["result"] = {"tools": [{"name": n, "description": "", "inputSchema": schemas.get(n, {})}
                                                for n in names]}
                elif msg.get("method") == "tools/call":
                    try:
                        value = sim.tool(msg["params"]["name"], msg["params"].get("arguments") or {}, token)
                        body["result"] = {"structuredContent": value, "content": [{"type": "text", "text": _json(value)}]}
                    except WorldError as exc:
                        status = 503 if exc.retryable else 400
                    except Exception:  # bad arguments: refuse at once, as a real service would
                        status = 400
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def world(self) -> dict:
        return {"mcp_url": self.url, "factory_token": "factory", "app_token": "app"}

    def tool(self, name: str, args: dict, token: str):
        c = self.client
        if name == "view":
            return {"personas": c["people"]}
        if name == "ask_person":
            self.asked.append(args)
            return {"answer": c["answers"][args["persona_id"]]}
        if name == "policy_list":
            return {"pages": [{"page_id": p} for p in c["policy"]]}
        if name == "policy_read":
            return {"text": c["policy"][args["page_id"]]}
        if name == "practice_reset":
            self.resets += 1
            self.practice = MemWorld(c["responses"])
            return {"ok": True}
        if name in ("mark_build_complete", "report_change_live"):
            self.releases.append((name, args))
            return {"ok": True}
        copy = self.live if token == "app" else self.practice
        return copy._rpc("tools/call", {"name": name, "arguments": args})["structuredContent"]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
