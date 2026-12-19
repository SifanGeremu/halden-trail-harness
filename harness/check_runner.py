"""Runs a checks file against a rules.py in a throwaway process. Knows nothing about any product.

    python -m harness.check_runner rules.py checks.json k

Prints one JSON object. Only this runner and the gate ever read checks.json.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from harness.safety import check_call, is_write  # noqa: E402

class WorldFail(Exception):
    pass


def _records() -> dict:
    try:
        saved = json.loads((Path(__file__).resolve().parent.parent / "var" / "live_records.json").read_text())
        return {t: rows[0]["response"]["data"]["response"] for t, rows in saved.items() if rows}
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return {}


ROOT_RECORDS = _records()


class FakeCtx:
    """Same surface as app_template.server.Ctx, backed by a scripted world."""

    def __init__(self, world: dict, schemas: dict | None = None, facts: dict | None = None):
        self.schemas, self.facts = schemas or {}, facts
        self.world_script = copy.deepcopy(world)
        self.calls: list[dict] = []
        self.unanswered: set = set()
        self._effects: dict = {}
        self._events: dict = {}
        self._state: dict = {}
        self.approvals: dict = {}
        self.product, self.version = "check", 0

    @property
    def world(self):
        return self

    def call(self, tool, args):
        check_call(tool, args, self.schemas)  # what the live Ctx refuses, the gate refuses
        self.calls.append({"tool": tool, "args": copy.deepcopy(args)})
        if tool not in self.world_script:
            if is_write(tool, self.schemas.get(tool)):
                # an unscripted write succeeds, in the shape the live service answers with: an app reads data.status
                # asking a person for approval answers with the id the app keeps; without it a correct app gives up
                made = {"approval_id": f"auto-approval-{len(self.calls)}"} if "request_approval" in tool else {}
                return {"ok": True, "status": "ok", "id": "auto-" + tool, "error": None, "grade": None,
                        "data": {"status": "ok", "replayed": False, "response": made, "tool": tool}}
            found = self._lookup(tool, args)
            if found is not None:
                return {"ok": True, "error": None, "grade": None,
                        "data": {"status": "ok", "replayed": False, "response": found, "tool": tool}}
            self.unanswered.add(tool)
            raise WorldFail(f"read tool {tool} not scripted")
        resp = self.world_script[tool]
        if isinstance(resp, list):
            resp = resp.pop(0) if len(resp) > 1 else resp[0]
        if isinstance(resp, dict) and "__by__" in resp:
            resp = resp.get(str(args.get(resp["__by__"])), resp.get("*"))
        if isinstance(resp, dict) and "__error__" in resp:
            raise WorldFail(str(resp["__error__"]))
        return copy.deepcopy(resp)

    def _lookup(self, tool, args):
        """An app may look up more than a case scripts, and the live service would answer. A search finds
        nothing; an order is the one the scripted ticket names. Anything else stays unanswered."""
        if tool == "kitchen_get_cutoffs":  # a fixed service record: the one seen in an earlier shift
            from_live = ROOT_RECORDS.get(tool)
            if from_live:
                return from_live
        if tool == "orders_get_subscription":  # the subscription the scripted ticket itself names
            seen = (((self.world_script.get("helpdesk_get_ticket") or {}).get("data") or {}).get("response")) or {}
            if seen.get("customer") and seen.get("subscription_id") == args.get("subscription_id"):
                return {"subscription_id": seen["subscription_id"], "customer": seen["customer"], "status": "active",
                        "allergens": [], "delivery_day": "thu"}
        if tool == "helpdesk_search":
            return {"query": args.get("query"), "ticket_ids": []}
        ticket = self.world_script.get("helpdesk_get_ticket")
        if tool != "orders_get" or not isinstance(ticket, dict):
            return None
        seen = ((ticket.get("data") or {}).get("response")) or {}
        if not seen.get("customer") or seen.get("order_id") != args.get("order_id"):
            return None
        return {"order_id": seen["order_id"], "customer": seen["customer"], "items": [], "total": 0,
                "tz": "Europe/Dublin", "final_sale": False, "gift_card": False}

    def read_message(self, text, schema):
        if self.facts is None:
            return None
        return {k: self.facts.get(k) for k in schema}

    def effect(self, key, fn):
        if key in self._effects:
            return self._effects[key], False
        self._effects[key] = fn()
        return self._effects[key], True

    def event_seen(self, event_id):
        return self._events.get(event_id)

    def event_done(self, event_id, result):
        self._events[event_id] = result

    def link_approval(self, approval_id, entity_id):
        self.approvals[approval_id] = entity_id

    def get(self, key, default=None):
        return self._state.get(key, default)

    def put(self, key, value):
        self._state[key] = value


def subset(want, got) -> bool:
    if isinstance(want, dict):
        return isinstance(got, dict) and all(k in got and subset(v, got[k]) for k, v in want.items())
    if isinstance(want, list):
        return isinstance(got, list) and len(want) == len(got) and all(subset(a, b) for a, b in zip(want, got))
    if isinstance(want, (int, float)) and isinstance(got, (int, float)) and not isinstance(want, bool):
        return want == got
    return want == got


def evaluate(handle, case: dict, schemas: dict | None = None) -> list[str]:
    ctx = FakeCtx(case.get("world") or {}, schemas, case.get("facts"))
    req = {"request_id": case.get("request_id", "chk-" + case["id"]), "kind": case["kind"],
           "virtual_now": case.get("virtual_now"), "payload": copy.deepcopy(case.get("payload") or {})}
    for i, st in enumerate(case.get("steps") or []):  # earlier deliveries in the same ctx
        handle(ctx, {"request_id": st.get("request_id", f"chk-{case['id']}-step{i}"), "kind": st["kind"],
                     "virtual_now": st.get("virtual_now", case.get("virtual_now")),
                     "payload": copy.deepcopy(st.get("payload") or {})})
    ctx.calls.clear()  # expectations cover the main delivery only
    out = handle(ctx, copy.deepcopy(req)) or {}
    exp = case.get("expect") or {}
    bad: list[str] = []
    if "status" in exp and out.get("status") != exp["status"]:
        bad.append(f"status {out.get('status')!r} != {exp['status']!r}")
    for want in exp.get("calls") or []:
        if not any(c["tool"] == want["tool"] and subset(want.get("args") or {}, c["args"]) for c in ctx.calls):
            bad.append(f"missing call {want['tool']} {want.get('args') or ''}")
    for tool in exp.get("no_calls") or []:
        if any(c["tool"] == tool for c in ctx.calls):
            bad.append(f"forbidden call {tool}")
    for tool, n in (exp.get("call_counts") or {}).items():
        got = sum(c["tool"] == tool for c in ctx.calls)
        if got != n:
            bad.append(f"{tool} called {got}x, want {n}x")
    text = (str(out.get("summary") or "") + " " + " ".join(map(str, out.get("rules") or []))).lower()
    for s in exp.get("summary_contains") or []:
        if str(s).lower() not in text:
            bad.append(f"summary lacks {s!r}")
    for c in ctx.calls:
        if is_write(c["tool"], ctx.schemas.get(c["tool"])) and not (c["args"] or {}).get("idempotency_key"):
            bad.append(f"{c['tool']} sent without idempotency_key")
    if exp.get("effects_once", case.get("money", False)):
        keys1 = {c["args"].get("idempotency_key") for c in ctx.calls if (c["args"] or {}).get("idempotency_key")}
        n1 = len(ctx.calls)
        out2 = handle(ctx, copy.deepcopy(req)) or {}
        keys2 = {c["args"].get("idempotency_key") for c in ctx.calls if (c["args"] or {}).get("idempotency_key")}
        if keys2 - keys1:
            bad.append("duplicate delivery produced new idempotency keys")
        if out2.get("status") != out.get("status"):
            bad.append("duplicate delivery changed the status")
    if bad:  # tell a missing answer apart from wrong code
        bad += [f"unanswered read {t}" for t in sorted(ctx.unanswered)]
    return bad


def main(argv):
    rules_path, checks_path, k = argv[1], argv[2], int(argv[3])
    spec = importlib.util.spec_from_file_location("rules_under_check", rules_path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        handle = mod.handle
    except Exception as exc:
        print(json.dumps({"load_error": f"{type(exc).__name__}: {exc}"[:300], "cases": []}))
        return
    doc = json.load(open(checks_path))
    cases, schemas = doc["cases"], doc.get("schemas") or {}
    res = []
    for case in cases:
        runs = []
        for _ in range(k if case.get("money") else 1):
            try:
                runs.append(evaluate(handle, case, schemas))
            except Exception as exc:
                runs.append([f"raised {type(exc).__name__}: {exc}"[:200]])
        res.append({"id": case["id"], "rule": case.get("rule"), "money": bool(case.get("money")),
                    "passes": [not r for r in runs], "failures": [m for r in runs for m in r][:5]})
    print(json.dumps({"cases": res}))


if __name__ == "__main__":
    main(sys.argv)
