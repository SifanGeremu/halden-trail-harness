"""The examiner writes checks from the mold. It is never the builder: different model, and its
output goes to a checks store the builder's workdir has no path to."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from harness.contract import CHECK_FORMAT
from harness.mold import Mold

SYSTEM = ("You are an independent examiner. You have never seen the implementation. "
          "You write checks from the client's rules only, to catch wrong money, missed approvals and missed hand-offs.")


def _json(text: str):
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        raise ValueError("no JSON in examiner reply")
    return json.loads(m.group(1))


STATUSES = {"handled", "deferred", "rejected"}


def valid_case(c, tools: set | None = None) -> bool:
    """A malformed or impossible check would fail every correct build, so it is dropped and re-asked."""
    ok = (isinstance(c, dict) and c.get("id") and c.get("kind") and isinstance(c.get("expect"), dict)
          and c["expect"] and isinstance(c.get("payload", {}), dict) and isinstance(c.get("world", {}), dict))
    if not ok:
        return False
    exp = c["expect"]
    if "status" in exp and exp["status"] not in STATUSES:
        return False
    if tools:
        used = {x.get("tool") for x in exp.get("calls") or [] if isinstance(x, dict)} | set(exp.get("no_calls") or []) \
            | set(exp.get("call_counts") or {}) | set(c.get("world") or {})
        if not used <= tools:
            return False
    return True


class Examiner:
    def __init__(self, llm, model: str, store: str | Path = "checks_store"):
        self.llm, self.model, self.store = llm, model, Path(store)

    def path(self, product: str, version: int) -> Path:
        return self.store / product / f"v{version}" / "checks.json"

    def write(self, mold: Mold, builder_model: str, *, rounds: int = 3, samples: dict | None = None) -> dict:
        if self.model == builder_model:
            raise ValueError("examiner and builder must use different models")
        self.tools = set((samples or {}).get("tools") or [])
        cases: list[dict] = []
        tokens = 0
        cost = 0.0
        want = [r for r in mold.rules]
        for _ in range(rounds):
            have = {c.get("rule") for c in cases}
            todo = [r for r in want if r.id not in have]
            if not todo:
                break
            prompt = ("Client rules (the mold):\n" + "\n".join(f"- {r.id}: {r.text}" + (" [DEFAULT: nobody stated this]" if r.is_default else "")
                                                                for r in todo)
                      + ("\n\nREAL service responses and tool parameters from the practice services. Every `world` response you write MUST use exactly these field names and units, and every asserted call arg must be a real parameter:\n" + json.dumps(samples)[:20000] if samples else "")
                      + "\n\n" + CHECK_FORMAT)
            rep = self.llm.complete(SYSTEM, prompt, self.model)
            tokens += rep.tokens
            cost += rep.cost
            try:
                got = [c for c in _json(rep.text).get("cases", []) if valid_case(c, self.tools)]
            except ValueError:
                got = []
            seen = {c["id"] for c in cases}
            cases += [c for c in got if c["id"] not in seen]
        p = self.path(mold.product, mold.version)
        p.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps({"product": mold.product, "mold_sha": mold.sha(), "model": self.model, "cases": cases}, indent=1, sort_keys=True)
        p.write_text(body)
        covered = {c.get("rule") for c in cases}
        return {"path": str(p), "sha": hashlib.sha256(body.encode()).hexdigest()[:12], "cases": len(cases),
                "money_cases": sum(bool(c.get("money")) for c in cases),
                "uncovered": [r.id for r in mold.rules if r.id not in covered],
                "tokens": tokens, "cost": cost}

    def strengthen(self, mold: Mold, survivors: list[dict]) -> int:
        """A planted bug got through. Ask for sharper checks, telling the examiner only the kind of bug
        (never the code). Returns the number of cases added."""
        p = self.path(mold.product, mold.version)
        doc = json.loads(p.read_text())
        kinds = sorted({f"{s['kind']}: {s['desc']}" for s in survivors})
        prompt = ("Our checks missed these kinds of planted bugs: " + "; ".join(kinds[:12])
                  + ".\nRules:\n" + "\n".join(f"- {r.id}: {r.text}" for r in mold.rules)
                  + "\nAdd cases with NEW ids at every boundary (exactly at, one below, one above each limit), for "
                    "each money amount, for cases where the rule must not fire, and assert the exact calls and amounts.\n"
                  + CHECK_FORMAT)
        rep = self.llm.complete(SYSTEM, prompt, self.model)
        try:
            got = [c for c in _json(rep.text).get("cases", []) if valid_case(c, getattr(self, "tools", None))]
        except ValueError:
            got = []
        seen = {c["id"] for c in doc["cases"]}
        new = [c for c in got if c["id"] not in seen]
        doc["cases"] += new
        p.write_text(json.dumps(doc, indent=1, sort_keys=True))
        self.last_cost = (rep.tokens, rep.cost)
        return len(new)

    def review(self, mold: Mold, check_ids: list[str]) -> dict:
        """Checks that failed in EVERY build are suspect. Ask the examiner (never the builder) whether each is a
        faithful consequence of the stated rules. Wrong or ambiguous ones are removed and recorded, not hidden."""
        p = self.path(mold.product, mold.version)
        doc = json.loads(p.read_text())
        mine = [c for c in doc["cases"] if c["id"] in set(check_ids)]
        if not mine:
            return {}
        prompt = ("Client rules:\n" + "\n".join(f"- {r.id}: {r.text}" for r in mold.rules)
                  + "\n\nEvery independent build disagreed with these checks. For each, decide whether it is a FAITHFUL "
                    "consequence of the stated rules, or WRONG (contradicts a rule or invents behaviour) or AMBIGUOUS "
                    "(the rules do not decide it). Output ONLY JSON: {\"verdicts\": [{\"id\": ..., \"verdict\": "
                    "\"faithful\"|\"wrong\"|\"ambiguous\", \"reason\": \"...\"}]}\n\nChecks:\n" + json.dumps(mine)[:30000])
        rep = self.llm.complete(SYSTEM, prompt, self.model)
        self.last_cost = (rep.tokens, rep.cost)
        try:
            vs = {v["id"]: v for v in _json(rep.text).get("verdicts", []) if isinstance(v, dict) and v.get("id")}
        except ValueError:
            return {}
        drop = {i for i, v in vs.items() if v.get("verdict") in ("wrong", "ambiguous") and i in check_ids}
        doc["cases"] = [c for c in doc["cases"] if c["id"] not in drop]
        doc.setdefault("disputed", []).extend({"id": i, "verdict": vs[i]["verdict"], "reason": str(vs[i].get("reason", ""))[:300]} for i in sorted(drop))
        p.write_text(json.dumps(doc, indent=1, sort_keys=True))
        return {i: vs[i] for i in drop}
