"""python3 -m harness.resume <order_id> — ask the running front door to continue a paused order.

It only leaves a note in the state database; the door process does the work, because it serves the
traffic. If the door is not running, start it and it picks the note up.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from door import ROOT, Store


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    path = Path(os.environ.get("STATE_PATH", "var/state.sqlite"))
    store = Store(path if path.is_absolute() else ROOT / path)
    view = store.order_view(args[0])
    if not view:
        print(f"no order {args[0]!r} in the current run", file=sys.stderr)
        return 1
    if view["state"] == "live":
        print("that order is already live", file=sys.stderr)
        return 1
    store.kv_set("resume", args[0])
    print(f"resume requested for {args[0]} (was: {view['note'][:200]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
