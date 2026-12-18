"""P4 exit check: build a product from its mold alone, check it with an independent examiner,
gate it, and print the verdict.

    python3 -m harness.run_p4 molds/<product>/mold.yaml [--schemas var/schemas.json]

Models come from the router (builder and examiner differ) and llm.from_env()."""
import argparse
import json
import re
import sys

from harness.gate import Gate
from harness.ledger import Ledger
from harness.llm import from_env
from harness.mold import Mold
from harness.router import Router
from harness.stages import Pipeline

# Tools of the harness/world protocol itself; everything else is a client service the product may call.
PROTOCOL_TOOLS = re.compile(r"^(view|ask_person|policy_.*|practice_reset|mark_.*|report_.*)$")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("mold")
    ap.add_argument("--schemas", default="var/schemas.json")
    ap.add_argument("--samples", default=None, help="samples.json captured from the practice copy (harness.samples)")
    ap.add_argument("--builder", default="claude-sonnet-5-5")
    ap.add_argument("--examiner", default="claude-opus-5-5")
    ap.add_argument("--attempts", type=int, default=3)
    a = ap.parse_args(argv)
    mold = Mold.load(a.mold)
    samples = None
    try:
        allj = json.load(open(a.schemas))
        from harness.samples import for_prompt
        cap = json.load(open(a.samples)) if a.samples else {}
        samples = for_prompt(cap, {k: v for k, v in allj.items() if not PROTOCOL_TOOLS.match(k)})
        if not cap:
            print("WARNING: no captured response samples; models will guess field names", file=sys.stderr)
    except OSError:
        pass
    router = Router()
    router.set_route("implement", "claude-code", a.builder, "run_p4 builder")
    router.set_route("examine", "claude-code", a.examiner, "run_p4: examiner differs from builder")
    llm = from_env()
    pipe = Pipeline(router=router, ledger=Ledger(), llm_for=lambda h, m: llm, gate=Gate(), max_attempts=a.attempts)
    out = pipe.run(mold, samples)
    v = out.get("verdict") or {}
    print(json.dumps({"ok": out["ok"], "attempts": out.get("attempts"), "reasons": v.get("reasons"),
                      "checks": v.get("checks"), "money_checks": v.get("money_checks"),
                      "mutation": {k: v.get("mutation", {}).get(k) for k in ("total", "killed", "kill_rate", "critical_kill_rate")},
                      "survivors": [(s["kind"], s["desc"], s["line"]) for s in v.get("mutation", {}).get("survivors", [])]},
                     indent=1))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
