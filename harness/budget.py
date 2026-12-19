"""Spending limits and the kill switch.

Every model call is reserved against a per-run cap and a lifetime cap BEFORE it is sent, at its
worst-case price. A `STOP` file stops model calls and new money actions. Identical calls within a
run are cached on disk, so resuming after a crash does not pay twice.

For a key with no limit of its own: HARNESS_SPEND_FILE keeps one total across every state folder, and
HARNESS_STRICT_SPEND=1 charges the worst case for any call whose real cost is unknown.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

from harness.llm import LLM, Reply, Truncated, estimate_cost

ROOT = Path(__file__).resolve().parent.parent
RUN_CAP = 8.00        # one run: build with retries, a change order, and reading messages in the shift
LIFETIME_CAP = 30.00  # all runs on this machine; three graded attempts plus practice
SERVING_RESERVE = 0.75  # of RUN_CAP, kept for reading messages: building can never use it up


class BudgetError(Exception):
    pass


def var_dir() -> Path:
    return Path(os.environ.get("HARNESS_VAR") or ROOT / "var")


def stopped(root: str | Path | None = None) -> bool:
    return (Path(root or var_dir()) / "STOP").exists()


def _strict() -> bool:
    return os.environ.get("HARNESS_STRICT_SPEND") == "1"


class Budget:
    """spend.json outlives runs: it is not part of the state that a new run archives."""

    def __init__(self, root: str | Path | None = None, run_id: str = "local",
                 run_cap: float | None = None, lifetime_cap: float | None = None):
        self.root = Path(root or var_dir())
        self.path = Path(os.environ.get("HARNESS_SPEND_FILE") or self.root / "spend.json")
        self.run_id = run_id
        self.run_cap = float(os.environ.get("HARNESS_RUN_CAP", RUN_CAP) if run_cap is None else run_cap)
        self.lifetime_cap = float(os.environ.get("HARNESS_LIFETIME_CAP", LIFETIME_CAP) if lifetime_cap is None else lifetime_cap)
        self.lock = threading.RLock()
        self.pending = 0.0

    def rows(self) -> list[dict]:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return []

    def spent(self, run_id: str | None = None) -> float:
        return round(sum(r["cost"] for r in self.rows() if run_id is None or r["run_id"] == run_id), 6)

    def reserve(self, worst: float, serving: bool = False) -> None:
        with self.lock:
            if stopped(self.root):
                raise BudgetError("STOP file present: no model calls")
            run, life = self.spent(self.run_id) + self.pending + worst, self.spent() + self.pending + worst
            reserve = float(os.environ.get("HARNESS_SERVING_RESERVE", SERVING_RESERVE))
            cap = self.run_cap if serving else self.run_cap - min(reserve, self.run_cap / 4)
            if run > cap:
                raise BudgetError(f"run cap ${cap:.2f} would be exceeded (${run:.2f})")
            if life > self.lifetime_cap:
                raise BudgetError(f"lifetime cap ${self.lifetime_cap:.2f} would be exceeded (${life:.2f})")
            self.pending += worst

    def settle(self, worst: float, model: str, cost: float) -> None:
        with self.lock:
            self.pending = max(0.0, self.pending - worst)
            if cost <= 0:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.rows() + [{"ts": time.time(), "run_id": self.run_id, "model": model, "cost": cost}]))
            tmp.replace(self.path)


class BudgetLLM(LLM):
    """Wraps a real model: cache first, then reserve, call, settle."""

    def __init__(self, inner: LLM, budget: Budget):
        self.inner, self.budget, self.name = inner, budget, inner.name
        self.seen: dict[str, int] = {}
        self.is_serving = False

    def serving(self) -> "BudgetLLM":
        """The same model and budget, allowed to spend the reserve kept for the shift."""
        out = BudgetLLM(self.inner, self.budget)
        out.seen, out.is_serving = self.seen, True
        return out

    def complete(self, system, prompt, model, max_tokens: int = 16000):
        key = hashlib.sha256(json.dumps([self.budget.run_id, model, system, prompt, max_tokens]).encode()).hexdigest()[:32]
        with self.budget.lock:
            nth = self.seen.get(key, 0)  # the k-th identical ask replays the k-th answer
            self.seen[key] = nth + 1
        cached = self.budget.root / "llm_cache" / f"{key}-{nth}.json"
        if cached.exists():
            d = json.loads(cached.read_text())
            return Reply(d["text"], d["model"], d["tokens"], 0.0)
        worst = estimate_cost(model, (len(system) + len(prompt)) // 3, max_tokens)
        self.budget.reserve(worst, self.is_serving)
        try:
            rep = self.inner.complete(system, prompt, model, max_tokens=max_tokens)
        except Truncated as exc:
            self.budget.settle(worst, model, exc.cost)
            raise
        except Exception as exc:
            # a 4xx refusal is not billed; a timeout, dropped line or 5xx may have been
            status = getattr(getattr(exc, "response", None), "status_code", None)
            unknown = _strict() and not (status and 400 <= status < 500)
            self.budget.settle(worst, model, worst if unknown else 0.0)
            raise
        self.budget.settle(worst, model, worst if _strict() and rep.tokens <= 0 else rep.cost)
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps({"text": rep.text, "model": rep.model, "tokens": rep.tokens}))
        return rep
