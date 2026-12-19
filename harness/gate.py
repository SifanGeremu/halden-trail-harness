"""The gate: the only reader of checks. Releases a version when every rule is covered, every
check passes (money checks k times in a row), the safety scan is clean and the mutation run
shows the checks catch planted bugs. Writes gate/<product>/<version>.json."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harness.builder import scan
from harness.mutation import mutants

CRITICAL = {"compare", "constant", "arith", "drop_call"}
ROOT = Path(__file__).resolve().parent.parent


def run_checks(rules_path: str, checks_path: str, k: int, timeout: int = 90) -> dict:
    try:
        p = subprocess.run([sys.executable, "-E", "-s", str(ROOT / "harness" / "check_runner.py"), rules_path, checks_path, str(k)],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
                           env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
        return json.loads(p.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        return {"load_error": "checks timed out", "cases": []}
    except (json.JSONDecodeError, IndexError):
        return {"load_error": "checks crashed: " + (p.stderr or "")[-200:], "cases": []}


def failure_kinds(failing: list[dict]) -> dict:
    """rule -> coarse kinds of failure. This, never the check itself, is what the builder is told."""
    out: dict = {}
    for c in failing:
        for f in c["failures"]:
            if f.startswith("status"):
                k = "wrong outcome status"
            elif f.startswith("missing call"):
                k = "a required service call was not made: " + f.split()[2]
            elif f.startswith("forbidden call"):
                k = "a forbidden service call was made: " + f.split()[2]
            elif "called" in f and "want" in f:
                k = "a service call happened the wrong number of times: " + f.split()[0]
            elif f.startswith("summary lacks"):
                k = "the summary/rules list does not name the rule applied"
            elif "idempotency" in f or "duplicate" in f:
                k = "duplicate delivery was not safe (idempotency)"
            elif f.startswith("unanswered read"):
                k = "the code looked up something this case does not provide: " + f.split()[2]
            elif f.startswith("raised"):
                k = "the code raised an error"
            else:
                k = "other"
            out.setdefault(c.get("rule") or "-", set()).add(k)
    return {r: sorted(v) for r, v in out.items()}


def passed(res: dict) -> bool:
    return not res.get("load_error") and bool(res["cases"]) and all(all(c["passes"]) for c in res["cases"])


class Gate:
    def __init__(self, out: str | Path = "gate", k: int = 3, min_kill: float = 0.7, deployer=None, max_mutants: int = 60,
                 min_critical: float = 0.85):
        self.out, self.k, self.min_kill, self.deployer, self.max_mutants = Path(out), k, min_kill, deployer, max_mutants
        self.min_critical = min_critical

    def run(self, mold, rules_path: str, checks_path: str, *, manifest: dict | None = None) -> dict:
        t0 = time.time()
        src = Path(rules_path).read_text()
        doc = json.loads(Path(checks_path).read_text())
        checks = doc["cases"]
        reasons: list[str] = []
        problems = scan(src)
        if problems:
            reasons.append("safety scan: " + "; ".join(problems[:5]))
        covered = {c.get("rule") for c in checks}
        uncovered = [r.id for r in mold.rules if r.type == "decision" and r.id not in covered]
        if uncovered:
            reasons.append("rules without a check: " + ", ".join(uncovered))
        res = run_checks(rules_path, checks_path, self.k) if not problems else {"cases": [], "load_error": "scan failed"}
        failing = [c for c in res["cases"] if not all(c["passes"])]
        if res.get("load_error"):
            reasons.append("rules failed to load: " + res["load_error"])
        if failing:
            reasons.append(f"{len(failing)} checks failed")
        money_flaky = [c["id"] for c in res["cases"] if c["money"] and any(c["passes"]) and not all(c["passes"])]
        mut = {"run": False}
        if not reasons:
            mut = self.mutation(src, checks_path, mold)
            if mut["total"] == 0 or mut["kill_rate"] < self.min_kill:
                reasons.append(f"mutation kill rate {mut['kill_rate']} < {self.min_kill}")
            if mut["total"] and mut["critical_kill_rate"] < self.min_critical:
                reasons.append(f"checks too weak: boundary/money-call mutants killed {mut['critical_kill_rate']} < {self.min_critical}")
        rec = {"product": mold.product, "version": mold.version, "mold_sha": mold.sha(), "passed": not reasons,
               "reasons": reasons, "k": self.k, "checks": len(checks),
               "money_checks": sum(bool(c.get("money")) for c in checks),
               "uncovered_rules": uncovered,
               "rules_without_check_by_design": {r.id: r.type for r in mold.rules if r.type != "decision" and r.id not in covered}, "failing_rules": sorted({c["rule"] for c in failing if c.get("rule")}),
               "failing_checks": [c["id"] for c in failing], "disputed_checks": doc.get("disputed", []),
               "failure_notes": {c["id"]: c["failures"][:2] for c in failing[:40]},
               "failure_kinds": failure_kinds(failing), "weak_checks_only": bool(reasons) and not failing and not uncovered and not problems and not res.get("load_error"), "money_flaky": money_flaky,
               "rules_sha": __import__("hashlib").sha256(src.encode()).hexdigest()[:12],
               "isolation": {"builder_manifest": manifest, "checks_path_in_builder_workdir": str(Path(checks_path).parent) in str(Path(rules_path).resolve())},
               "mutation": mut, "secs": round(time.time() - t0, 2), "ts": time.time()}
        p = self.out / mold.product / f"{mold.version}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec, indent=1, sort_keys=True))
        if rec["passed"] and self.deployer is not None:
            self.deployer.mark_gated(mold.product, mold.version)
        return rec

    def mutation(self, src: str, checks_path: str, mold) -> dict:
        ms = mutants(src, self.max_mutants)
        base = Path(tempfile.mkdtemp(prefix="mut-"))

        def one(m):
            f = base / f"{m.id}.py"
            f.write_text(m.source)
            res = run_checks(str(f), checks_path, 1, timeout=60)
            killed = bool(res.get("load_error")) or any(not all(c["passes"]) for c in res["cases"])
            by = [c["id"] for c in res["cases"] if not all(c["passes"])][:3]
            return {"id": m.id, "kind": m.kind, "line": m.line, "desc": m.desc, "killed": killed, "caught_by": by}

        with ThreadPoolExecutor(8) as ex:
            rows = list(ex.map(one, ms))
        killed = sum(r["killed"] for r in rows)
        crit = [r for r in rows if r["kind"] in CRITICAL]
        return {"run": True, "total": len(rows), "killed": killed,
                "kill_rate": round(killed / len(rows), 3) if rows else 0.0,
                "critical_total": len(crit),
                "critical_kill_rate": round(sum(r["killed"] for r in crit) / len(crit), 3) if crit else 1.0,
                "survivors": [r for r in rows if not r["killed"]], "mutants": rows}
