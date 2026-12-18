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
