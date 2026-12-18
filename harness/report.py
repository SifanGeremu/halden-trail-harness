"""python3 -m harness.report [run_id] — a secret-free summary of a run, to paste into a chat."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from harness.budget import Budget, var_dir

SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|whsec_\S+|swrelay\.\S+|swanpat_\S+|eyJ[A-Za-z0-9_.-]{20,}|gh[sp]_\w+)")


def _jsonl(path: Path) -> list[dict]:
    out = []
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def build(var: Path, run_id: str | None = None) -> str:
    runs = var / "runs"
    if run_id is None:
        dirs = sorted(runs.glob("*"), key=lambda p: p.stat().st_mtime) if runs.exists() else []
        if not dirs:
            return "no runs yet"
        d = dirs[-1]
    else:
        d = runs / re.sub(r"[^a-z0-9]+", "-", run_id.lower()).strip("-")[:64]
        if not d.is_dir():
            return f"no run {run_id}"
    out = [f"# Run {d.name}"]

    qa = [r for p in d.glob("conversations/*/*.jsonl") for r in _jsonl(p)]
    asked = [r for r in qa if r.get("kind") == "qa"]
    out.append(f"\n## Questions ({len(asked)} answered, {sum(r.get('kind') == 'error' for r in qa)} errors)")
    out += [f"- {r['persona']}: {r['question']}\n  - {r['answer'][:300]}" for r in asked]

    for mold in sorted(d.glob("molds/*/mold.yaml")):
        out.append(f"\n## Rules ({mold.parent.name})\n```yaml\n{mold.read_text()[:8000]}\n```")

    out.append("\n## Gate")
    for p in sorted(d.glob("gate/*/*.json")):
        g = json.loads(p.read_text())
        out.append(f"- v{p.stem}: {'PASS' if g['passed'] else 'FAIL'}; {g['checks']} checks; reasons: {g['reasons']}; "
                   f"failures: {json.dumps(g.get('failure_kinds'))}; disputed: {len(g.get('disputed_checks') or [])}; "
                   f"without check by design: {g.get('rules_without_check_by_design')}")
    if (d / "rehearsal.json").exists():
        out.append("\n## Rehearsal\n" + (d / "rehearsal.json").read_text()[:3000])

    deliveries = [r for p in d.glob("deliveries/*.jsonl") for r in _jsonl(p)]
    bad = [r for r in deliveries if r.get("errors") or r.get("secs", 0) > 20]
    statuses: dict = {}
    for r in deliveries:
        statuses[r.get("status")] = statuses.get(r.get("status"), 0) + 1
    out.append(f"\n## Deliveries: {len(deliveries)} {statuses}; slow or retried: {len(bad)}")
    out += [f"- {r['request_id']} {r['kind']} {r['status']} {r['secs']}s {r.get('errors')}" for r in bad[:30]]
    failed = [r for r in _jsonl(var / "deliveries.jsonl") if r.get("error")]
    out += [f"- FAILED {r.get('request_id')} {r.get('kind')}: {r.get('error')}" for r in failed[:30]]

    out.append("\n## Changes")
    for p in d.glob("releases/*.jsonl"):
        out += [f"- v{r['version']} {r['semver']}: {r['secs_order_to_live']}s from order to live, reported={r['reported']}, "
                f"diff={r['diff']}" for r in _jsonl(p)]

    budget = Budget(var, d.name)
    spent = sum(r["cost"] for r in budget.rows() if re.sub(r"[^a-z0-9]+", "-", r["run_id"].lower()).strip("-")[:64] == d.name)
    out.append(f"\n## Spend (estimate)\n- this run ${spent:.3f}; all runs ${budget.spent():.3f} of ${budget.lifetime_cap:.2f}")
    return SECRET.sub("[secret]", "\n".join(out)) + "\n"


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    state = os.environ.get("STATE_PATH")
    print(build(Path(state).parent if state else var_dir(), args[0] if args else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
