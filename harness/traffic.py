"""Traffic channel: pass each delivery to the right version and say which one served it.

* A ticket is pinned to the version that was live when it first arrived. Later events for it
  (approval.decided, re-sent requests) go to that version, so one ticket never sees two policies.
* New tickets, schedule jobs and unmatched events go to the live version at claim time.
* A version that is down is restarted once; a pinned version that stays down falls back to live.
* Every delivery is recorded in deliveries/<run>.jsonl with the version that served it.

Plugs into door.py as `app.dispatch(app, args, calls) -> (result, meta)`. The door keeps
doing the claim/finish dedupe, so the same request_id is answered once.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import world as _world
from door import approval_bits, first_str

from harness.deploy import DeployError, Deployer

ROOT = Path(__file__).resolve().parent.parent


class TrafficError(Exception):
    pass


def ticket_of(payload) -> str | None:
    tid = first_str(payload, {"ticketid", "entityid", "caseid", "orderid"}) if payload else None
    if tid is None and isinstance(payload, dict):
        inner = payload.get("ticket")
        if isinstance(inner, dict) and inner.get("id"):
            tid = str(inner["id"])
    return tid


class Traffic:
    def __init__(self, store, deployer: Deployer, product: str, *, timeout: float = 85.0,
                 out_dir: str | Path = ROOT / "deliveries"):
        self.store, self.deployer, self.product = store, deployer, product
        self.timeout = timeout
        self.out_dir = Path(out_dir)

    # -- routing -----------------------------------------------------------
    def pinned(self, ticket_id: str) -> int | None:
        with self.store.lock:
            row = self.store.conn.execute("SELECT version FROM ticket_pin WHERE ticket_id=?", (ticket_id,)).fetchone()
        return int(row["version"]) if row else None

    def pin(self, ticket_id: str, version: int) -> int:
        """First writer wins, so concurrent deliveries for one ticket agree."""
        with self.store.lock:
            self.store.conn.execute(
                "INSERT OR IGNORE INTO ticket_pin (ticket_id, product_id, version, pinned_at) VALUES (?,?,?,?)",
                (ticket_id, self.product, int(version), time.time()))
            self.store.conn.commit()
        return self.pinned(ticket_id)  # type: ignore[return-value]

    def route(self, kind: str, payload, event: bool = False) -> tuple[int, str | None, bool]:
        """-> (version, ticket_id, pinned_before)."""
        live = self.deployer.live(self.product)
        if live is None:
            raise TrafficError(f"{self.product} has no live version")
        kind = (kind or "").lower()
        ticket_id = ticket_of(payload)
        if "approval" in kind and ticket_id is None:
            _event, approval_id, _ok = approval_bits(payload)
            if approval_id:
                ticket_id = self.store.kv_get(f"approval:{approval_id}")
                if ticket_id is None:
                    case = self.store.case_by_approval(approval_id)
                    ticket_id = case.ticket_id if case else None
        if not ticket_id or kind.startswith("schedule"):
            return live, ticket_id, False
        before = self.pinned(ticket_id)
        if before is not None:
            return before, ticket_id, True
        if "approval" in kind or event:  # an approval or other webhook never opens a ticket
            return live, ticket_id, False
        return self.pin(ticket_id, live), ticket_id, False

    # -- forwarding --------------------------------------------------------
    def _post(self, version: int, args: dict, budget: float):
        ep = self.deployer.endpoint(self.product, version)
        if not ep:
            raise TrafficError(f"v{version} has no endpoint")
        req = urllib.request.Request(
            ep[0] + "/deliver", data=_world.dumps(args), method="POST",
            headers={"Content-Type": "application/json", "X-Harness-Token": ep[1]})
        try:
            with urllib.request.urlopen(req, timeout=max(1.0, budget)) as r:
                return _world.loads(r.read())
        except urllib.error.HTTPError as exc:
            raise TrafficError(f"v{version} answered {exc.code}") from exc

    def forward(self, app, args: dict, calls: list) -> tuple[dict, dict]:
        t0 = time.monotonic()
        version, ticket_id, was_pinned = self.route(str(args.get("kind") or ""), args.get("payload"),
                                                    str(args.get("request_id")).startswith("whook:"))
        tried, out, used, fallback = [], None, version, False
        order = [version]
        live = self.deployer.live(self.product)
        if live is not None and live != version:
            order.append(live)  # last resort: a pinned version that cannot come back
        for cand in order:
            for attempt in (0, 1):
                budget = self.timeout - (time.monotonic() - t0)
                if args.get("_deadline"):
                    budget = min(budget, float(args["_deadline"]) - time.time())
                if budget <= 0:
                    break
                try:
                    out, used = self._post(cand, args, budget), cand
                    break
                except (TrafficError, urllib.error.URLError, ConnectionError, OSError) as exc:
                    tried.append(f"v{cand}: {exc}")
                    if attempt == 0 and not self.deployer.ensure_running(self.product, cand):
                        break
            if out is not None:
                fallback = used != version
                break
        if out is None:
            raise TrafficError("no version could serve the delivery: " + "; ".join(tried))
        result, meta = out["result"], out["meta"]
        result["served_by_version"] = str(used)
        meta["served_by_version"] = used
        meta["pinned_version"] = version
        calls.extend(meta.get("world_calls") or [])
        self._record(args, ticket_id, version, used, was_pinned, fallback, result, time.monotonic() - t0, tried)
        return result, meta

    __call__ = forward

    def _record(self, args, ticket_id, pinned, used, was_pinned, fallback, result, secs, tried):
        row = self.store.active_order()
        run = (row["run_id"] if row and row["run_id"] else None) or "local"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.time(), "run_id": run, "product": self.product,
               "request_id": args.get("request_id"), "kind": args.get("kind"),
               "virtual_now": args.get("virtual_now"), "ticket_id": ticket_id,
               "served_by_version": used, "pinned_version": pinned, "was_pinned": was_pinned,
               "fallback": fallback, "commit": self.deployer.commit_of(self.product, used),
               "status": result.get("status"), "secs": round(secs, 3), "errors": tried}
        self.store.append_jsonl(self.out_dir / f"{run}.jsonl", rec)


class Fleet:
    """One traffic channel per product; deliveries are routed by product_id."""

    def __init__(self, store, deployer: Deployer, out_dir):
        self.store, self.deployer, self.out_dir = store, deployer, out_dir
        self.by_product: dict[str, Traffic] = {}

    def add(self, product: str) -> Traffic:
        self.by_product[product] = Traffic(self.store, self.deployer, product, out_dir=self.out_dir)
        return self.by_product[product]

    def forward(self, app, args: dict, calls: list):
        pid = args.get("product_id")
        tr = self.by_product.get(str(pid)) if pid else None
        if tr is None and pid:  # never hand one client's request to another client's app
            raise TrafficError(f"unknown product_id {pid!r}")
        if tr is None:
            live = [t for t in self.by_product.values() if self.deployer.live(t.product) is not None]
            if len(live) != 1:
                raise TrafficError(f"unknown product_id {pid!r}")
            tr = live[0]  # a call that omits product_id goes to the only live product
        return tr.forward(app, args, calls)


def discover(root: str | Path) -> dict[str, dict[int, str]]:
    """products/<product>/v<N>/rules.py -> {product: {N: path}}. Any product the harness built."""
    found: dict[str, dict[int, str]] = {}
    for rules in sorted(Path(root).glob("*/v*/rules.py")):
        v = rules.parent.name[1:]
        if v.isdigit():
            found.setdefault(rules.parent.parent.name, {})[int(v)] = str(rules)
    return found


def attach_fleet(app, store, catalog: dict[str, dict[int, str]], state_path, *,
                 out_dir: str | Path = ROOT / "deliveries") -> Fleet:
    dep = Deployer(store, state_path)
    fleet = Fleet(store, dep, out_dir)
    for product, versions in catalog.items():
        for n, path in versions.items():
            dep.register(product, n, path)
        dep.recover(product)
        if dep.live(product) is None:
            first = min(versions)
            dep.start(product, first)
            dep.switch(product, first)
        fleet.add(product)
    app.dispatch = fleet.forward
    app.deployer = dep

    def switcher(n, product=None):
        p = product or (next(iter(fleet.by_product)) if len(fleet.by_product) == 1 else None)
        if p is None:
            raise TrafficError("change order needs a product_id")
        dep.start(p, n)
        dep.switch(p, n)
    app.switcher = switcher
    return fleet


def attach(app, store, product: str, versions: dict[int, str], state_path, *, live: int = 1,
           out_dir: str | Path = ROOT / "deliveries") -> Traffic:
    """Wire a front door to versioned runtimes. `versions` maps number -> rules.py path."""
    dep = Deployer(store, state_path)
    for n, path in versions.items():
        dep.register(product, n, path, commit=None)
    dep.recover(product)
    if dep.live(product) is None:
        dep.start(product, live)
        dep.switch(product, live)
    tr = Traffic(store, dep, product, out_dir=out_dir)
    app.dispatch = tr.forward
    app.deployer = dep
    return tr
