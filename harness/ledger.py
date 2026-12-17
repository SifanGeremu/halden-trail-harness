"""Append-only ledger: one JSON line per stage run, ledger/<product>.jsonl."""
from __future__ import annotations

import json
import time
from pathlib import Path

FIELDS = ("product", "stage", "harness", "model", "tokens", "cost", "secs",
          "outcome", "commit", "run_id", "issue")


class Ledger:
    def __init__(self, root: str | Path = "ledger"):
        self.root = Path(root)

    def path(self, product: str) -> Path:
        return self.root / f"{product}.jsonl"

    def append(self, product: str, stage: str, *, harness: str, model: str,
               tokens: int = 0, cost: float = 0.0, secs: float = 0.0,
               outcome: str, commit: str | None = None,
               run_id: str | None = None, issue: int | None = None) -> dict:
        row = {"ts": time.time(), "product": product, "stage": stage,
               "harness": harness, "model": model, "tokens": int(tokens),
               "cost": float(cost), "secs": float(secs), "outcome": outcome,
               "commit": commit, "run_id": run_id, "issue": issue}
        self.root.mkdir(parents=True, exist_ok=True)
        with self.path(product).open("a") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
        return row

    def rows(self, product: str) -> list[dict]:
        p = self.path(product)
        if not p.exists():
            return []
        return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]

    def totals(self, product: str) -> dict:
        """Figures are always derived from rows, never typed by hand."""
        rs = self.rows(product)
        return {"stages": len(rs),
                "tokens": sum(r["tokens"] for r in rs),
                "cost": round(sum(r["cost"] for r in rs), 6),
                "secs": round(sum(r["secs"] for r in rs), 3)}

    def by_commit(self, product: str, commit: str) -> list[dict]:
        return [r for r in self.rows(product) if r.get("commit") == commit]
