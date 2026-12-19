"""Capture what the practice services really return, once, and hand the same shapes to the builder
and the examiner. Without this, two models guess two sets of field names (the interim's failure).

Domain-neutral: it reads the tool list the world publishes, calls only read-only tools on the
PRACTICE copy, and feeds ids found in earlier responses into later calls.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

READ = re.compile(r"(^|_)(get|find|list|read|search|returns|fetch)(_|$)")
SKIP = re.compile(r"reset|ask_person|mark_|report_|view$")
IDLIKE = re.compile(r"(^|_)id$|^id$|email|number")
# an id or an address quoted in prose: letters, a dash or underscore, then digits
IN_TEXT = re.compile(r"\b[A-Za-z]{1,8}[-_]\d+(?:[-_][A-Za-z0-9]+)*\b|[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
WHO = ("customer", "query")  # parameters that take whatever identifies a person or their order
MAX_TRIES = 12


def _nouns(tool: str) -> list[str]:
    skip = {"get", "find", "list", "read", "search", "fetch", "returns", "customer"}
    return [t[:-1] if t.endswith("s") and len(t) > 3 else t for t in tool.split("_")[1:] if t not in skip]


def _ids(x, found: dict, nouns=(), depth=0):
    """Harvest candidate argument values from a response: every *_id / id / email string."""
    if depth > 6:
        return
    if isinstance(x, dict):
        for k, v in x.items():
            if isinstance(v, (str, int)) and not isinstance(v, bool) and IDLIKE.search(k):
                found.setdefault(k, []).append(v)
                if k == "id" and depth <= 3:  # a bare id belongs to the noun the tool is about
                    for n in nouns:
                        found.setdefault(f"{n}_id", []).append(v)
            elif isinstance(v, str) and k in ("customer", "order", "ticket", "subscription", "approval") and v and " " not in v:
                found.setdefault(f"{k}_id", []).append(v)
            elif isinstance(v, list) and v and all(isinstance(i, (str, int)) for i in v):
                one = k[:-1] if k.endswith("_ids") else f"{k[:-1]}_id" if k in ("orders", "tickets", "subscriptions", "approvals", "customers") else None
                if one:
                    found.setdefault(one, []).extend(v)
            _ids(v, found, nouns, depth + 1)
    elif isinstance(x, list):
        for v in x[:20]:
            _ids(v, found, nouns, depth + 1)


def _candidates(pname: str, found: dict, seed: dict):
    if pname in seed:
        return [seed[pname]]
    out = list(found.get(pname, []))
    stem = pname.split("_")[0]
    out += [v for k, vs in found.items() if k.startswith(stem) for v in vs]
    if pname in WHO:
        out += [v for k in ("customer_id", "email", "customer_email", "order_id") for v in found.get(k, [])]
    if pname in WHO or IDLIKE.search(pname):  # last, the ids quoted in prose: a wrong one is just refused
        quoted = found.get("_text", [])
        out += sorted(quoted, key=lambda v: not str(v).lower().startswith(stem[:1]))
    return list(dict.fromkeys(map(str, out)))[:MAX_TRIES]


def refused(resp) -> str:
    """The error a service answered with, if it did: such an answer shows no record."""
    if not isinstance(resp, dict):
        return ""
    data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    body = data.get("response") if isinstance(data.get("response"), dict) else resp
    if resp.get("ok") is False or data.get("status") == "error" or body.get("error"):
        return str(body.get("error") or resp.get("error") or "error")
    return ""


DECLARE = ("No real record could be read with the tools below. From each tool's description, write the record it "
           "returns: one JSON object per tool with flat snake_case keys, using the words of the description and of "
           "the parameter names, and a plausible example value of the right type for each. Amounts are integers in "
           "minor units. Descriptions are summaries: the record of an order or purchase also has `items`, a list of objects with name and price. Output ONLY a JSON object {tool name: record}.")


def live_records() -> dict:
    """{tool: [{"args":..,"response":..}]} saved from a live shift, already in the shape the app is handed."""
    path = Path(os.environ.get("HARNESS_LIVE_RECORDS") or Path(__file__).resolve().parent.parent / "var" / "live_records.json")
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def declare(ask, schemas: dict, descriptions: dict, captured: dict, out_dir: str | Path) -> dict:
    """One record shape, written once, for lookups that showed none: without it the builder and the examiner
    each guess field names, or the examiner writes nothing. ask(prompt, system) -> text."""
    seen = captured.setdefault("responses", {})
    for tool, rows in live_records().items():  # a record read in an earlier shift beats a guessed shape
        if tool in schemas and tool not in seen:
            seen[tool] = rows
    # refused every id we had, or never called because we had none
    unread = set(captured.get("errors") or {}) | set(captured.get("not_called") or [])
    missing = sorted(t for t in unread if t not in seen and t in schemas)
    if not missing:
        return captured
    prompt = json.dumps({t: {"does": (descriptions or {}).get(t, ""),
                             "params": list((schemas[t] or {}).get("properties", {}))} for t in missing})
    found = re.search(r"\{.*\}", ask(prompt, DECLARE), re.S)
    shapes = json.loads(found.group()) if found else {}
    # the envelope is real: copy it from any call that did answer
    real = next((r["response"] for rows in seen.values() for r in rows
                 if isinstance(r["response"], dict) and isinstance(r["response"].get("data"), dict)
                 and "response" in r["response"]["data"]), None)
    declared = []
    for tool in missing:
        record = shapes.get(tool)
        if not isinstance(record, dict) or not record:
            continue
        resp = dict(real, data=dict(real["data"], response=record, tool=tool)) if real else record
        captured.setdefault("responses", {})[tool] = [{"args": {}, "response": resp}]
        declared.append(tool)
    captured["declared"] = declared
    (Path(out_dir) / "samples.json").write_text(json.dumps(captured, indent=1, default=str))
    return captured


def capture(world, schemas: dict, out_dir: str | Path, *, seed: dict | None = None, per_tool: int = 3,
            hints=None) -> dict:
    """-> {"responses": {tool: [{"args":..,"response":..}]}, "errors": {...}, "tools": [...]}.
    hints: anything the client already told us (view, request, answers, policy pages)."""
    seed = seed or {}
    found: dict = {}
    for k, v in seed.items():
        found.setdefault(k, []).append(v)
    if hints:
        _ids(hints, found)
        found["_text"] = list(dict.fromkeys(IN_TEXT.findall(json.dumps(hints, default=str))))
    responses: dict = {}
    errors: dict = {}
    tried: set = set()
    todo = [t for t in schemas if READ.search(t) and not SKIP.search(t)]
    for _ in range(4):  # a pass can unlock ids for the next
        progressed = False
        for tool in list(todo):
            sch = schemas[tool] or {}
            props, req = sch.get("properties", {}), sch.get("required", [])
            options = []
            for p in req:
                t = (props.get(p) or {}).get("type")
                if p in ("days",) or t == "integer":
                    options.append([props[p].get("default", 90) if props.get(p) else 90])
                else:
                    options.append(_candidates(p, found, seed))
            if any(not o for o in options):
                continue
            tries = 0
            for combo in _product(options)[:MAX_TRIES]:
                args = dict(zip(req, combo))
                key = (tool, json.dumps(args, sort_keys=True, default=str))
                if key in tried:
                    continue
                tried.add(key)
                try:
                    resp = world.call(tool, args)
                except Exception as exc:
                    errors.setdefault(tool, []).append(f"{type(exc).__name__}: {exc}"[:150])
                    continue
                if refused(resp):
                    errors.setdefault(tool, []).append(refused(resp)[:150])
                    continue
                if isinstance(resp, dict) and req and not any(resp.values()):
                    continue  # an empty answer to a wrong id shows no field shapes
                responses.setdefault(tool, []).append({"args": args, "response": resp})
                _ids(resp, found, _nouns(tool))
                tries += 1
                progressed = True
                if tries >= per_tool:
                    break
            if tries:
                todo.remove(tool)
        if not progressed:
            break
    out = {"responses": responses, "errors": errors, "not_called": sorted(todo)}
    p = Path(out_dir)
    p.mkdir(parents=True, exist_ok=True)
    (p / "samples.json").write_text(json.dumps(out, indent=1, default=str))
    return out


def _product(options):
    combos = [[]]
    for o in options:
        combos = [c + [v] for c in combos for v in o]
    return combos or [[]]


def _slim(schema: dict, description: str = "") -> dict:
    """Parameter names, types and descriptions: what is needed to call a tool."""
    props = {k: {"type": v.get("type"), **({"description": v["description"][:120]} if v.get("description") else {}),
                 **({"enum": v["enum"]} if v.get("enum") else {})} for k, v in (schema.get("properties") or {}).items()}
    out = {"params": props, "required": schema.get("required", [])}
    if description:
        out["does"] = description[:300]
    return out


def for_prompt(captured: dict, schemas: dict | None = None, descriptions: dict | None = None,
               limit: int = 60000) -> dict:
    """What builders and the examiner see. Captured responses come FIRST and are always complete JSON.
    Keys starting with "_" are for the harness's own validation and are never put in a prompt."""
    out: dict = {}
    if captured and captured.get("responses"):
        out["captured_responses"] = {t: v[:2] for t, v in captured["responses"].items()}
        if len(json.dumps(out, default=str)) > limit:
            out["captured_responses"] = {t: v[:1] for t, v in captured["responses"].items()}
        out["note"] = "Use EXACTLY these field names and units in every service response and every read of one."
        if captured.get("declared"):
            out["note"] += (" The records of " + ", ".join(captured["declared"]) + " were written from the tool "
                            "descriptions, not observed: an app must treat a missing or unexpected field as unknown, "
                            "move no money on it, and hand the request to a person. Such a shape may be wrong about nesting "
                            "or a field's exact name: look for each value at the top level and one level down, under its "
                            "obvious names, before calling it missing.")
    out["tools"] = {t: _slim(s, (descriptions or {}).get(t, "")) for t, s in (schemas or {}).items()}
    out["_schemas"] = schemas or {}
    return out


def main(argv=None) -> int:
    """python3 -m harness.samples <mcp_url> <factory_token> [out_dir]  (read-only calls on the practice copy)"""
    import sys
    from world import World
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2:
        print(main.__doc__, file=sys.stderr)
        return 2
    w = World(args[0], args[1], "")
    w.discover()
    out = capture(w, w.schemas, args[2] if len(args) > 2 else "var")
    print(f"{sum(len(v) for v in out['responses'].values())} responses from {len(out['responses'])} tools; "
          f"{len(out['not_called'])} not called")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
