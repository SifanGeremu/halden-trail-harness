"""Stage routing: which coding harness and model runs each stage, and why it changed.

Every change is appended to ledger/routing.jsonl with its reason. The measured effect is
computed from ledger rows (stage cost and time before vs after the change), never typed.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from harness.ledger import Ledger

STAGES = ("analyse", "plan", "implement", "evaluate", "examine")
DEFAULTS = {s: ("claude-code", "claude-sonnet-5-5") for s in STAGES}


class Router:
    def __init__(self, ledger: Ledger | None = None, root: str | Path = "ledger", defaults: dict | None = None,
                 mirror: str | Path | None = None, run_id: str | None = None):
        self.ledger = ledger or Ledger(root)
        self.log_path = Path(root) / "routing.jsonl"
        self.mirror = Path(mirror) if mirror else None
        self.run_id = run_id
        self.table = dict(defaults or DEFAULTS)
        for ch in self.changes():  # replay, so a restart keeps the current routes
            self.table[ch["stage"]] = (ch["harness"], ch["model"])

    def route(self, stage: str, builder_model: str | None = None) -> tuple[str, str]:
        if stage not in self.table:
            raise KeyError(f"unknown stage {stage}")
        harness, model = self.table[stage]
        if stage == "examine" and builder_model and model == builder_model:
            raise ValueError("the examiner must use a different model from the builder")
        return harness, model

    def set_route(self, stage: str, harness: str, model: str, reason: str) -> dict:
        if not reason.strip():
            raise ValueError("a routing change needs a reason")
        if stage not in STAGES:
            raise KeyError(f"unknown stage {stage}")
        old = self.table.get(stage)
        if old == (harness, model):
            return {}
        rec = {"ts": time.time(), "stage": stage, "harness": harness, "model": model,
               "previous": list(old) if old else None, "reason": reason.strip()}
        if self.run_id:
            rec["run_id"] = self.run_id
        line = json.dumps(rec, sort_keys=True) + "\n"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a") as f:
            f.write(line)
        if self.mirror and self.mirror.resolve() != self.log_path.resolve():
            self.mirror.parent.mkdir(parents=True, exist_ok=True)
            with self.mirror.open("a") as f:
                f.write(line)
        self.table[stage] = (harness, model)
        return rec

    def record_start(self, reason: str) -> None:
        """Log the routes this run starts with, even when they match the defaults."""
        # ponytail: also scan the mirror, so a door restart of a finished run does not append start rows again.
        seen = {(c.get("run_id"), c["stage"], c["harness"], c["model"]) for c in self.changes()}
        if self.mirror and self.mirror.exists() and self.mirror.resolve() != self.log_path.resolve():
            seen |= {(c.get("run_id"), c["stage"], c["harness"], c["model"])
                     for c in (json.loads(l) for l in self.mirror.read_text().splitlines() if l.strip())}
        for stage, (harness, model) in self.table.items():
            if (self.run_id, stage, harness, model) in seen:
                continue
            rec = {"ts": time.time(), "stage": stage, "harness": harness, "model": model,
                   "previous": None, "reason": reason.strip(), "start": True}
            if self.run_id:
                rec["run_id"] = self.run_id
            line = json.dumps(rec, sort_keys=True) + "\n"
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a") as f:
                f.write(line)
            if self.mirror and self.mirror.resolve() != self.log_path.resolve():
                self.mirror.parent.mkdir(parents=True, exist_ok=True)
                with self.mirror.open("a") as f:
                    f.write(line)

    def changes(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(l) for l in self.log_path.read_text().splitlines() if l.strip()]

    def effect(self, product: str, change: dict) -> dict:
        """Mean cost and seconds of the stage's ledger rows before vs after the change."""
        rows = [r for r in self.ledger.rows(product) if r["stage"] == change["stage"]]
        def mean(rs, k):
            return round(sum(r[k] for r in rs) / len(rs), 6) if rs else None
        before = [r for r in rows if r["ts"] < change["ts"]]
        after = [r for r in rows if r["ts"] >= change["ts"] and r["model"] == change["model"]]
        ok = lambda rs: round(sum(r["outcome"] == "pass" for r in rs) / len(rs), 3) if rs else None
        return {"stage": change["stage"], "n_before": len(before), "n_after": len(after),
                "cost_before": mean(before, "cost"), "cost_after": mean(after, "cost"),
                "secs_before": mean(before, "secs"), "secs_after": mean(after, "secs"),
                "pass_before": ok(before), "pass_after": ok(after)}
