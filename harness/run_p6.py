"""P6 rehearsal for one product. Free by default: it prints the plan and runs only local checks.

    python3 -m harness.run_p6 <product>                 # print the plan (nothing runs)
    python3 -m harness.run_p6 <product> --local-only    # run the free hardening suite
    python3 -m harness.run_p6 <product> --paid --yes-spend   # still prints the plan; the paid steps are
                                                             # run by hand, one at a time, from the plan

The paid steps (model calls, practice-copy questions) are never started from here without both flags,
and even then this module only prints the exact commands: spending stays a decision a person makes."""
from __future__ import annotations

import argparse
import subprocess
import sys


def plan(product: str) -> list[dict]:
    return [
        {"n": 1, "paid": False, "why": "fault, duplicate and schedule-job hardening against the real runtime context",
         "cmd": "python3 -m unittest test_harness_p6 test_harness_p5 test_harness_p4 test_harness_p3"},
        {"n": 2, "paid": False, "why": "whole suite stays green",
         "cmd": "python3 -m unittest"},
        {"n": 3, "paid": True, "why": "capture real tool responses from the practice copy (no model; uses practice calls)",
         "cmd": "python3 -m harness.samples <mcp_url> <factory_token> var"},
        {"n": 4, "paid": True, "why": "discovery: persona questions and follow-ups (model + ask_person budget)",
         "cmd": f"python3 -m harness.run_p2 {product} <mcp_url> <factory_token>"},
        {"n": 5, "paid": True, "why": "build, examine, gate and mutate from the mold (builder and examiner models)",
         "cmd": f"python3 -m harness.run_p4 molds/{product}/mold.yaml --samples var/samples.json"},
        {"n": 6, "paid": True, "why": "full practice run through the versioned front door, then a change order",
         "cmd": "HARNESS_VERSIONED=1 python3 door.py"},
    ]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("product")
    ap.add_argument("--local-only", action="store_true")
    ap.add_argument("--paid", action="store_true")
    ap.add_argument("--yes-spend", action="store_true")
    a = ap.parse_args(argv)
    steps = plan(a.product)
    if a.paid and not a.yes_spend:
        print("refused: --paid needs --yes-spend too; nothing was run", file=sys.stderr)
        return 2
    for s in steps:
        print(f"{s['n']}. [{'PAID' if s['paid'] else 'free'}] {s['why']}\n     {s['cmd']}")
    if a.local_only:
        for s in steps:
            if not s["paid"] and s["n"] == 1:  # step 2 is the whole suite, which includes this one
                r = subprocess.run(s["cmd"].split(), check=False)
                if r.returncode:
                    return r.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
