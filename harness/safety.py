"""One validator for service calls, used by the live Ctx and by the check runner, so the gate
catches exactly what the live service would refuse. Product-neutral."""
from __future__ import annotations

import hashlib
import json
import re

# Tools of the harness/world protocol. Generated code never calls these.
PROTOCOL_TOOLS = re.compile(r"^(view|ask_person|practice_reset|mark_.*|report_.*|endpoint_.*|run_webhook_send)$")
READ_TOOL = re.compile(r"(^|_)(get|find|list|read|search|view|returns|fetch)(_|$)")
MONEY_KEY = re.compile(r"amount|cents|price|total|fee|credit$|refund$|deposit|charge", re.I)
MONEY_TOOL = re.compile(r"(^|_)(payments?|refund|credit|charge|payout|transfer)(_|$)", re.I)


class ArgError(ValueError):
    pass


def is_write(tool: str, schema: dict | None = None) -> bool:
    """A tool is a write when its schema takes an idempotency_key; names are only the fallback."""
    if schema and schema.get("properties"):
        return "idempotency_key" in schema["properties"]
    return not READ_TOOL.search(tool)


def is_money(tool: str, args: dict) -> bool:
    return bool(MONEY_TOOL.search(tool)) or any(MONEY_KEY.search(str(k)) for k in (args or {}))


FREE_TEXT = re.compile(r"reason|note|memo|comment|description|summary|message|text|body", re.I)
PER_DELIVERY = {"request_id", "event_id", "delivery_id", "webhook_id", "timestamp", "virtual_now"}


def subject_of(payload) -> str:
    """What a delivery is about, stable when it is sent again under a new id. "" when nothing in the
    payload says which piece of work this is (a job that carries only its name, or nothing)."""
    if not isinstance(payload, dict):
        return ""
    for name in ("approval_id", "ticket_id"):
        if payload.get(name):
            return f"{name}:{payload[name]}"
    rest = {k: v for k, v in payload.items() if k not in PER_DELIVERY}
    return json.dumps(rest, sort_keys=True, default=str) if set(rest) - {"job"} else ""


def write_fingerprint(tool: str, args: dict, subject: str) -> str:
    """The idempotency key is left out, so code that derives it from the request id cannot pay twice.
    For money, wording is left out too; for a reply or a note the wording is the action."""
    money = is_money(tool, args)
    same = {k: v for k, v in (args or {}).items()
            if k != "idempotency_key" and not (money and FREE_TEXT.search(k))}
    raw = json.dumps([tool, subject, same], sort_keys=True, default=str)
    return "write:" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def _types(schema: dict) -> list[str]:
    t = schema.get("type")
    return t if isinstance(t, list) else [t] if t else []


def _problems(value, schema: dict, path: str, out: list):
    name = path.rsplit(".", 1)[-1]
    types = _types(schema)
    number = isinstance(value, (int, float)) or type(value).__name__ == "Decimal"
    if number and not isinstance(value, bool) and (MONEY_KEY.search(name) or "integer" in types):
        if type(value) is not int:
            out.append(f"{path} must be an integer (minor units), got {type(value).__name__}")
            return
    if value is not None and types:
        ok = {"string": isinstance(value, str), "integer": type(value) is int,
              "number": number and not isinstance(value, bool), "boolean": isinstance(value, bool),
              "object": isinstance(value, dict), "array": isinstance(value, list), "null": False}
        if not any(ok.get(t, True) for t in types):
            out.append(f"{path} must be {'/'.join(types)}, got {type(value).__name__}")
            return
    if schema.get("enum") and value not in schema["enum"]:
        out.append(f"{path} must be one of {schema['enum']}")
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        for k, v in value.items():
            if props and k not in props:
                out.append(f"unknown argument {path}.{k}" if path else f"unknown argument {k}")
                continue
            _problems(v, props.get(k) or {}, f"{path}.{k}" if path else k, out)
        out.extend(f"missing argument {path + '.' if path else ''}{r}"
                   for r in schema.get("required") or [] if r not in value)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _problems(v, schema.get("items") or {}, f"{path}.{i}", out)


def problems(tool: str, args, schema: dict | None) -> list[str]:
    if not isinstance(args, dict):
        return [f"{tool}: arguments must be an object"]
    out: list = []
    _problems(args, schema or {}, "", out)
    return [f"{tool}: {p}" for p in out]


def check_call(tool: str, args, schemas: dict | None) -> None:
    """Raise ArgError unless this exact call would be accepted. `schemas` empty = tool list unknown."""
    if PROTOCOL_TOOLS.match(tool):
        raise ArgError(f"{tool} is a harness tool; product code may not call it")
    if schemas and tool not in schemas:
        raise ArgError(f"unknown tool {tool}")
    found = problems(tool, args, (schemas or {}).get(tool))
    if found:
        raise ArgError("; ".join(found[:4]))
