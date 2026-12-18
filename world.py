"""MCP client for the Sim Hours world. Factory token before the shift, app token after."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal

FACTORY_TOOLS = {
    "view",
    "ask_person",
    "mark_build_complete",
    "report_change_live",
    "practice_reset",
}

# Logical name -> extra normalized schema names.
ALIASES = {
    "ticket_id": ["ticketid"],
    "order_id": ["orderid", "ordernumber", "orderno"],
    "line_id": ["lineid", "itemid", "lineitemid"],
    "amount": ["amount", "refundamount", "creditamount", "value"],
    "idempotency_key": ["idempotencykey", "idempotency"],
    "body": ["body", "message", "text", "content", "reply", "note", "comment"],
    "text": ["text", "body", "message", "content", "reply", "note", "comment"],
    "status": ["status"],
    "channel": ["channel", "channelid", "channelname"],
    "summary": ["summary", "reason", "description"],
    "email": ["email", "customeremail"],
    "customer_id": ["customerid", "requesterid", "userid"],
    "days": ["days", "windowdays", "withindays"],
    "persona_id": ["personaid", "personid"],
    "question": ["question", "prompt"],
    "version": ["version"],
    "commit_sha": ["commitsha", "sha"],
    "repo_url": ["repourl", "repository"],
    "product_id": ["productid"],
    "notes": ["notes"],
    "currency": ["currency"],
    "free": ["free", "prepaid"],
    "fee": ["fee", "labelfee"],
    "release": ["release"],
    "id": ["id"],
}


class WorldError(Exception):
    def __init__(self, message: str, retryable: bool, payload=None):
        super().__init__(message)
        self.retryable = retryable
        self.payload = payload


def norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _types(schema: dict) -> str | None:
    kind = schema.get("type")
    if isinstance(kind, list):
        if "number" in kind or "integer" in kind:
            return "number" if "number" in kind else "integer"
        if "string" in kind:
            return "string"
        return kind[0]
    return kind


def fit_enum(value, enum):
    if value in enum:
        return value
    needle = str(value).strip().lower()
    bare = needle.lstrip("#")
    for item in enum:
        hay = str(item).strip().lower()
        if hay == needle or hay.lstrip("#") == bare:
            return item
    for item in enum:
        if bare and bare in str(item).lower():
            return item
    return value


def flatten_schema(schema: dict) -> tuple[dict, list]:
    props = dict(schema.get("properties") or {})
    required = list(schema.get("required") or [])
    for sub in schema.get("allOf") or []:
        if isinstance(sub, dict):
            more, req = flatten_schema(sub)
            props.update(more)
            required.extend(req)
    return props, required


def _index(logical: dict) -> dict:
    index = {}
    for key, value in logical.items():
        if value is None:
            continue
        index.setdefault(norm(key), value)
        for alias in ALIASES.get(key, []):
            index.setdefault(alias, value)
    return index


def _lookup(prop: str, index: dict, schema: dict):
    key = norm(prop)
    if key in index:
        return index[key]
    description = norm(schema.get("description") or "")
    if "cent" in key or "cent" in description:
        if "amount" in index:
            return index["amount"]
    for known, value in index.items():
        if len(known) >= 5 and (known in key or key in known):
            return value
    return None


def coerce(value, schema: dict):
    if isinstance(schema, dict) and schema.get("enum"):
        value = fit_enum(value, schema["enum"])
    kind = _types(schema or {})
    key = norm((schema or {}).get("title") or "")
    desc = norm((schema or {}).get("description") or "")
    if isinstance(value, Decimal) and any(t in key or t in desc for t in ("cent", "minorunit")):
        return int((value * 100).to_integral_value())
    if kind == "string":
        if isinstance(value, Decimal):
            return format(value, "f")
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)
    if kind == "integer":
        if isinstance(value, Decimal):
            return int(value)
        return int(value)
    if kind == "number":
        if isinstance(value, Decimal):
            return value
        return Decimal(str(value))
    if kind == "boolean":
        if isinstance(value, str):
            return value.lower() in {"1", "true", "yes"}
        return bool(value)
    if kind == "object" and isinstance(value, dict):
        bound, _missing = bind_args(schema, value)
        return bound
    return value


def bind_args(schema: dict | None, logical: dict) -> tuple[dict, list[str]]:
    """Map logical arguments onto the tool's schema. Unknown required fields come back as missing."""
    schema = schema or {}
    props, required = flatten_schema(schema)
    if not props:
        return {k: v for k, v in logical.items() if v is not None}, []
    index = _index(logical)
    bound = {}
    missing: list[str] = []
    for name, prop_schema in props.items():
        prop_schema = prop_schema or {}
        if _types(prop_schema) == "object" and isinstance(logical.get(name), dict):
            nested, nested_missing = bind_args(prop_schema, logical[name])
            bound[name] = nested
            missing.extend(f"{name}.{item}" for item in nested_missing)
            continue
        found = _lookup(name, index, prop_schema)
        if found is None and "default" in prop_schema:
            found = prop_schema["default"]
        if found is None:
            continue
        if "cent" in norm(name) and isinstance(found, Decimal):
            found = int((found * 100).to_integral_value())
        else:
            found = coerce(found, prop_schema)
        bound[name] = found
    missing.extend(name for name in required if name not in bound)
    return bound, missing


def _tag_plain(value):
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


def dumps(obj) -> bytes:
    raw = json.dumps(obj, default=_tag, separators=(",", ":"))
    raw = re.sub(r'"__D_(-?\d+(?:\.\d+)?)__"', r"\1", raw)
    return raw.encode()


def _tag(value):
    if isinstance(value, Decimal):
        return f"__D_{format(value, 'f')}__"
    raise TypeError(type(value))


def loads(raw: bytes | str):
    if isinstance(raw, bytes):
        raw = raw.decode()
    return json.loads(raw, parse_float=Decimal)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class World:
    def __init__(self, mcp_url: str, factory_token: str, app_token: str):
        self.mcp_url = (mcp_url or "").rstrip("/")
        self.factory_token = factory_token or ""
        self.app_token = app_token or ""
        self.shift_live = False
        self.schemas: dict = {}
        self.descriptions: dict = {}
        self._ready = False
        self._opened: set[str] = set()
        self._sessions: dict[str, str] = {}
        self._lock = threading.RLock()
        self._local = threading.local()
        self._opener = urllib.request.build_opener(_NoRedirect)
        self._ids = 0

    def set_trace(self, bucket: list | None):
        self._local.trace = bucket

    def set_deadline(self, seconds: float | None):
        self._local.deadline = None if seconds is None else time.monotonic() + seconds

    def trace(self) -> list:
        return getattr(self._local, "trace", None) or []

    def token_for(self, tool: str) -> str:
        if tool in FACTORY_TOOLS or not self.shift_live:
            return self.factory_token
        return self.app_token

    def discover(self):
        with self._lock:
            if self._ready:
                return
            token = self.app_token if self.shift_live else self.factory_token
            self._open_locked(token)
            listed = self._rpc("tools/list", {}, token=token)
            tools = listed.get("tools") if isinstance(listed, dict) else []
            self.schemas = {}
            self.descriptions = {}
            for tool in tools or []:
                if isinstance(tool, dict) and tool.get("name"):
                    self.schemas[tool["name"]] = tool.get("inputSchema") or {}
                    self.descriptions[tool["name"]] = tool.get("description") or ""
            self._ready = True

    def _open_locked(self, token: str):
        if token in self._opened:
            return
        self._rpc("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "delivery-harness", "version": "1"},
        }, token=token)
        self._rpc("notifications/initialized", {}, notify=True, token=token)
        self._opened.add(token)

    def probe(self, tool: str, logical: dict) -> list[str]:
        self.discover()
        if tool not in self.schemas:
            return [f"missing tool {tool}"]
        _args, missing = bind_args(self.schemas.get(tool), logical)
        return missing

    def call(self, tool: str, logical: dict | None = None):
        logical = dict(logical or {})
        self.discover()
        token = self.token_for(tool)
        with self._lock:
            self._open_locked(token)
        schema = self.schemas.get(tool, {})
        if schema:
            args, missing = bind_args(schema, logical)
            if missing:
                raise WorldError(f"cannot bind {tool}: {', '.join(missing)}", retryable=False)
        else:
            args = {k: v for k, v in logical.items() if v is not None}
        return self._call_tool(tool, args, logical, token)

    def call_exact(self, tool: str, args: dict):
        """Generated code: the arguments go out as written. No aliasing, no coercion."""
        self.discover()
        token = self.token_for(tool)
        with self._lock:
            self._open_locked(token)
        return self._call_tool(tool, dict(args), dict(args), token)

    def _call_tool(self, tool: str, args: dict, logical: dict, token: str):
        # Reads and money calls retry the same body. Money calls already carry the stored key.
        delay = float(os.environ.get("HALDEN_RETRY_BASE", "0.5"))
        deadline = getattr(self._local, "deadline", None) or (time.monotonic() + 25)
        while True:
            try:
                result = self._rpc("tools/call", {"name": tool, "arguments": args}, token=token)
            except WorldError as exc:
                self._record(tool, logical, False, str(exc))
                if not exc.retryable or time.monotonic() + delay >= deadline:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 8)
                continue
            if isinstance(result, dict) and result.get("isError"):
                payload = unwrap(result)
                text = json.dumps(payload, default=str)[:300]
                retryable = _retryable_text(text)
                self._record(tool, logical, False, text)
                if retryable and time.monotonic() + delay < deadline:
                    time.sleep(delay)
                    delay = min(delay * 2, 8)
                    continue
                raise WorldError(text, retryable, payload)
            self._record(tool, logical, True, "")
            value = unwrap(result)
            self._sample(tool, args, value)
            return value

    def _sample(self, tool: str, args: dict, value):
        """Keep the first few real responses per tool. They become fixtures for parsing tests."""
        folder = os.environ.get("HALDEN_SAMPLES_DIR")
        if not folder or tool in FACTORY_TOOLS - {"view"}:
            return
        try:
            path = os.path.join(folder, f"{tool}.jsonl")
            os.makedirs(folder, exist_ok=True)
            if os.path.exists(path):
                with open(path, encoding="utf-8") as seen:
                    if sum(1 for _ in seen) >= 5:
                        return
            line = json.dumps({"args": args, "response": value}, default=_tag_plain)
            with self._lock, open(path, "a", encoding="utf-8") as handle:
                handle.write(scrub(line, self, limit=None).replace("\n", " ") + "\n")
        except Exception:
            pass

    def _record(self, tool: str, logical: dict, ok: bool, error: str):
        bucket = getattr(self._local, "trace", None)
        if bucket is None:
            return
        bucket.append({
            "tool": tool,
            "ok": ok,
            "key": logical.get("idempotency_key"),
            "error": scrub(error, self) if error else "",
        })

    def _rpc(self, method: str, params: dict, notify: bool = False, token: str | None = None):
        with self._lock:
            self._ids += 1
            call_id = self._ids
            session = self._sessions.get(token or "")
        message = {"jsonrpc": "2.0", "method": method}
        if not notify:
            message["id"] = call_id
        if params:
            message["params"] = params
        _status, payload, new_session = self._post(message, token or "", session, notify)
        if new_session and token:
            with self._lock:
                self._sessions[token] = new_session
        if notify:
            return None
        if not isinstance(payload, dict):
            raise WorldError("empty world response", retryable=True)
        if payload.get("error"):
            err = payload["error"]
            text = err.get("message") if isinstance(err, dict) else str(err)
            raise WorldError(str(text), _retryable_text(str(text)), err)
        return payload.get("result")

    def _post(self, message: dict, token: str, session: str | None, notify: bool):
        body = dumps(message)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "delivery-harness",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if session:
            headers["Mcp-Session-Id"] = session
        request = urllib.request.Request(self._endpoint(), data=body, headers=headers, method="POST")
        timeout = float(os.environ.get("HALDEN_HTTP_TIMEOUT", "30"))
        deadline = getattr(self._local, "deadline", None)
        if deadline:
            timeout = max(1.0, min(timeout, deadline - time.monotonic()))
        try:
            with self._opener.open(request, timeout=timeout) as response:
                raw = response.read()
                new_session = response.headers.get("Mcp-Session-Id")
                content_type = response.headers.get("Content-Type", "")
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
            if status in {301, 302, 303, 307, 308, 400, 401, 403, 404, 409, 422}:
                raise WorldError(f"HTTP {status}", retryable=False, payload=_maybe(raw))
            if status in {408, 429, 500, 502, 503, 504}:
                raise WorldError(f"HTTP {status}", retryable=True, payload=_maybe(raw))
            raise WorldError(f"HTTP {status}", retryable=status >= 500, payload=_maybe(raw))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise WorldError(str(exc), retryable=True)
        if notify:
            return status, None, new_session
        if "text/event-stream" in content_type:
            payload = _sse(raw)
        else:
            payload = loads(raw) if raw else {}
        return status, payload, new_session

    def _endpoint(self) -> str:
        url = getattr(self, "_url", None) or self.mcp_url
        return url


def unwrap(result):
    if not isinstance(result, dict):
        return result
    structured = result.get("structuredContent")
    if isinstance(structured, dict) and structured:
        return structured
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text") or ""
                try:
                    return loads(text)
                except json.JSONDecodeError:
                    return {"text": text}
    return result


def scrub(text: str, world: World, limit: int | None = 300) -> str:
    for token in (world.factory_token, world.app_token):
        if token:
            text = text.replace(token, "[token]")
    return text if limit is None else text[:limit]


def _retryable_text(text: str) -> bool:
    low = text.lower()
    return "503" in low or "502" in low or "504" in low or "timeout" in low or "temporarily" in low


def _maybe(raw: bytes):
    try:
        return loads(raw) if raw else None
    except json.JSONDecodeError:
        return raw.decode(errors="replace")[:300]


def _sse(raw: bytes):
    for line in raw.decode(errors="replace").splitlines():
        if line.startswith("data:"):
            data = line[5:].strip()
            if data:
                return loads(data)
    raise WorldError("empty event stream", retryable=True)
