"""Stage loop: analyse -> plan -> implement -> evaluate, with a bounded retry on gate failure.
Every stage writes a ledger row. Feedback to the builder names failing rules, never check contents."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from harness.builder import Builder
from harness.examiner import Examiner
from harness.gate import Gate
from harness.ledger import Ledger
from harness.mold import Mold
from harness.router import Router


class Pipeline:
    def __init__(self, *, router: Router, ledger: Ledger, llm_for, gate: Gate, products: str | Path = "products",
                 workroot: str | Path = "workdirs", checks_store: str | Path = "checks_store",
                 max_attempts: int = 3, max_strengthen: int = 2, commit_fn=None, run_id: str | None = None, issue: int | None = None):
        self.router, self.ledger, self.llm_for, self.gate = router, ledger, llm_for, gate
        self.products, self.workroot, self.checks_store = Path(products), workroot, checks_store
        self.max_attempts, self.max_strengthen, self.commit_fn, self.run_id, self.issue = max_attempts, max_strengthen, commit_fn, run_id, issue

    def _row(self, mold, stage, harness, model, t0, outcome, tokens=0, cost=0.0, commit=None):
        return self.ledger.append(mold.product, stage, harness=harness, model=model, tokens=tokens, cost=cost,
                                  secs=time.time() - t0, outcome=outcome, commit=commit,
                                  run_id=self.run_id, issue=self.issue)

    def run(self, mold: Mold, samples: dict | None = None) -> dict:
        t0 = time.time()
        if not mold.rules:
            self._row(mold, "analyse", "harness", "none", t0, "fail")
            return {"ok": False, "why": "mold has no rules"}
        self._row(mold, "analyse", "harness", "none", t0, "pass")
        t0 = time.time()
        self._row(mold, "plan", "harness", "none", t0, "pass")  # one handler per rule; deterministic plan
        bh, bm = self.router.route("implement")
        eh, em = self.router.route("examine", builder_model=bm)
        t0 = time.time()
        ex = Examiner(self.llm_for(eh, em), em, self.checks_store)
        info = ex.write(mold, bm, samples=samples)
        self._row(mold, "examine", eh, em, t0, "pass" if not info["uncovered"] else "partial", info["tokens"], info["cost"])
        builder = Builder(self.llm_for(bh, bm), bm, self.workroot)
        feedback, verdict, always_failing, b = None, None, None, None
        for attempt in range(1, self.max_attempts + 1):
            t0 = time.time()
            b = builder.build(mold, samples=samples, feedback=feedback)
            self._row(mold, "implement", bh, bm, t0, "fail" if b["problems"] else "pass", b["tokens"], b["cost"])
            t0 = time.time()
            verdict = self.gate.run(mold, b["rules_path"], info["path"], manifest=b["manifest"])
            for _ in range(self.max_strengthen):
                if verdict["passed"] or not verdict.get("weak_checks_only"):
                    break
                t1 = time.time()  # the checks are weak, not the code: the examiner works, not the builder
                added = ex.strengthen(mold, verdict["mutation"]["survivors"])
                tk, ct = getattr(ex, "last_cost", (0, 0.0))
                self._row(mold, "examine", eh, em, t1, "pass" if added else "fail", tk, ct)
                if not added:
                    break
                verdict = self.gate.run(mold, b["rules_path"], info["path"], manifest=b["manifest"])
            self._row(mold, "evaluate", "gate", "none", t0, "pass" if verdict["passed"] else "fail")
            if verdict["passed"]:
                return self._release(mold, b, verdict, attempt)
            f = set(verdict["failing_checks"])
            always_failing = f if always_failing is None else always_failing & f
            kinds = verdict.get("failure_kinds") or {}
            feedback = [{"rule": r, "note": "a check failed: " + "; ".join(kinds.get(r, ["unspecified"]))} for r in verdict["failing_rules"]] or \
                       [{"rule": "-", "note": "; ".join(verdict["reasons"])[:300]}]
        if always_failing and self.max_attempts >= 2 and b is not None:
            t1 = time.time()  # a check no build could satisfy may be the wrong one: the examiner reviews it
            dropped = ex.review(mold, sorted(always_failing))
            tk, ct = getattr(ex, "last_cost", (0, 0.0))
            self._row(mold, "review", eh, em, t1, "pass" if dropped else "none", tk, ct)
            if dropped:
                verdict = self.gate.run(mold, b["rules_path"], info["path"], manifest=b["manifest"])
                self._row(mold, "evaluate", "gate", "none", time.time(), "pass" if verdict["passed"] else "fail")
                if verdict["passed"]:
                    return self._release(mold, b, verdict, self.max_attempts)
        return {"ok": False, "attempts": self.max_attempts, "verdict": verdict}

    def _release(self, mold, b, verdict, attempt):
        dest = self.products / mold.product / f"v{mold.version}"
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy(b["rules_path"], dest / "rules.py")
        sha = self.commit_fn(mold, dest / "rules.py", verdict) if self.commit_fn else None
        if sha:
            self._row(mold, "release", "harness", "none", time.time(), "pass", commit=sha)
        return {"ok": True, "attempts": attempt, "verdict": verdict, "path": str(dest / "rules.py"), "commit": sha}
