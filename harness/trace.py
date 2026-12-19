"""python3 -m harness.trace — write TRACE.md: rule -> logged answer, release -> issue and ledger, rule -> checks.

Written after the graded runs. It reads conversations/, ledger/ and records/ here, and the molds,
checks and commits from the product and checks repositories when those are reachable. It adds nothing
to what the runs recorded, except reasons derived after the run from each rule's source tag.
"""
from __future__ import annotations

import base64
import collections
import json
import re
import subprocess

from pathlib import Path

import yaml

from harness.export_records import ORG, ROOT, RUNS, all_runs, commits, extra_runs, rows
from harness.mold import Mold, why


def gh_file(repo: str, path: str, ref: str = "HEAD") -> str:
    out = subprocess.run(["gh", "api", f"repos/{ORG}/{repo}/contents/{path}?ref={ref}", "--jq", ".content"],
                         capture_output=True, text=True, timeout=30, check=True).stdout
    return base64.b64decode(out).decode()


def cell(text, n: int = 220) -> str:
    text = " ".join(str(text).split()).replace("|", "/")
    return text if len(text) <= n else text[:n] + "..."


def reply(answer: str) -> str:
    try:
        data = json.loads(answer)
        if isinstance(data, dict) and isinstance(data.get("data"), dict) and data["data"].get("reply"):
            return data["data"]["reply"]
    except (ValueError, KeyError, TypeError):
        pass
    return answer


def evidence(source: str, talk: list[dict], orders: dict) -> str:
    """The logged row a rule's source tag points at."""
    tag = source.strip("[]")
    kind, _, rest = tag.partition(":")
    if kind == "policy":
        page = next((r for r in talk if r.get("kind") == "policy" and r.get("page_id") == rest), None)
        return f"Policy page `{rest}`: {cell(page.get('text'))}" if page else f"Policy page `{rest}`: text not logged"
    if kind == "default":
        return "Default: chosen by the harness, nobody stated it"
    if kind == "change":
        return f"Change order `{rest}`: {cell(orders.get(rest, 'text not logged'), 400)}"
    qa = [r for r in talk if r.get("kind") == "qa" and r.get("persona") == kind]
    k = int(rest.lstrip("q") or 0)
    if not 1 <= k <= len(qa):
        return "No logged answer for this tag"
    return f"Asked: {cell(qa[k - 1]['question'], 120)} Answer: {cell(reply(qa[k - 1]['answer']))}"


def passes(talk: list[dict]) -> list[list[dict]]:
    """A run may ask its questions more than once; each pass starts with a `view` row and counts q1 again."""
    out: list[list[dict]] = [[]]
    for r in talk:
        if r.get("kind") == "view" and out[-1]:
            out.append([])
        out[-1].append(r)
    return out or [[]]


def said(rule: dict, talk: list[dict]) -> bool:
    """Whether the row the rule's tag points at contains the rule's own words."""
    norm = lambda t: " ".join(str(t).split()).lower()
    kind, _, rest = rule["source"].strip("[]").partition(":")
    if kind == "policy":
        return any(norm(rule["text"]) in norm(r.get("text")) for r in talk
                   if r.get("kind") == "policy" and r.get("page_id") == rest)
    qa = [r for r in talk if r.get("kind") == "qa" and r.get("persona") == kind]
    k = int(rest.lstrip("q") or 0) if rest.startswith("q") else 0
    return 1 <= k <= len(qa) and norm(rule["text"]) in norm(reply(qa[k - 1]["answer"]))


def fill_reasons(path) -> list[dict]:
    """Fill empty reasons from the source tag. Derived after the run; product-repo history is unchanged."""
    raw = yaml.safe_load(Path(path).read_text())["rules"]
    mold = Mold.load(path)
    if any(not r.get("reason") for r in raw):
        mold.save(path)  # load fills empty reasons; write them back
    return yaml.safe_load(Path(path).read_text())["rules"]


def local_checks(run: str, version: int) -> list[dict] | None:
    short = run[:8] + "-" + run.split("-")[-1][-8:]
    path = ROOT / "records" / "checks" / short / f"v{version}" / "checks.json"
    if path.exists():
        return json.loads(path.read_text())["cases"]
    return None


def checks_for(repo: str, run: str, version: int) -> list[dict]:
    local = local_checks(run, version)
    if local is not None:
        return local
    return json.loads(gh_file(repo + "-checks", f"v{version}/checks.json"))["cases"]


def release_table(product: str, run: str, repo: str, ledger: list[dict]) -> list[str]:
    url = f"https://github.com/{ORG}/{repo}"
    out = ["| Commit | Message | Issue | Run | Ledger release row | Ledger issue |",
           "|---|---|---|---|---|---|"]
    for c in commits(repo):
        if not c["message"].startswith("App v"):
            continue
        row = next((r for r in ledger if r.get("commit") == c["sha"] and r["stage"] == "release"), None)
        state = "none" if row is None else "added after the run" if row.get("backfilled") else "written during the run"
        issue = re.search(r"Refs #(\d+)", c["message"])
        ledger_issue = "none" if row is None else ("empty" if row.get("issue") in (None, "") else str(row.get("issue")))
        out.append(f"| [`{c['sha'][:7]}`]({url}/commit/{c['sha']}) | {c['message']} | "
                   f"[#{issue[1]}]({url}/issues/{issue[1]}) | `{run}` | {state} | {ledger_issue} |")
    return out


def gate_section(rules, cases, gate) -> list[str]:
    mutation = gate["mutation"] if isinstance(gate.get("mutation"), dict) else {}
    mutants = mutation.get("mutants", [])
    disputed = {d.get("id") for d in gate.get("disputed_checks") or []}
    by_rule = collections.defaultdict(list)
    for case in cases:
        if case["id"] in disputed:
            continue
        for rid in str(case.get("rule") or "").split(","):
            if rid.strip():
                by_rule[rid.strip()].append(case)
    uncovered = [r["id"] for r in rules if not by_rule.get(r["id"])]
    lines = ["", f"### Gate v{gate.get('version', '?')}: checks per rule", "",
             f"{gate['checks']} checks, {gate['money_checks']} about money; money checks ran {gate['k']} times each, "
             f"{len(gate.get('money_flaky') or [])} changed result. Planted bugs caught: {mutation.get('killed')} of "
             f"{mutation.get('total')}. A bug can be caught by checks of more than one rule. "
             f"Rules with no check: {', '.join(uncovered) or 'none'}.", "",
             "| Rule | Checks | Money checks | Planted bugs caught by these checks |", "|---|---|---|---|"]
    for rule in rules:
        mine = by_rule.get(rule["id"], [])
        ids = {c["id"] for c in mine}
        caught = sum(bool(ids & set(m.get("caught_by") or [])) for m in mutants)
        lines.append(f"| {rule['id']} | {len(mine) or 0} | "
                     f"{sum(bool(c.get('money')) for c in mine)} | {caught} |")
    survivors = [m for m in mutants if not m.get("killed")]
    if survivors:
        sample = survivors[0]
        lines += ["", f"One surviving planted bug: `{sample.get('id')}` {sample.get('kind')} "
                  f"({sample.get('desc')}). A check that feeds already-read facts can miss a message-reading bug; "
                  "mutation only edits `rules.py`."]
    return lines


def halden_section() -> list[str]:
    mold_path = ROOT / "molds" / "halden-trail" / "mold.yaml"
    talk = rows(ROOT / "conversations" / "halden-trail" / "sim-hours-record.jsonl")
    rules = fill_reasons(mold_path)
    out = ["## Halden Trail", "",
           "The graded Halden build kept only a call log. The four questions and answers in "
           "`conversations/halden-trail/sim-hours-record.jsonl` were recovered after the run from the Sim Hours "
           "export. The mold was not generated from those replies. The mold was based on the written brief. "
           "See `conversations/halden-trail/PROVENANCE.md`.",
           "Empty `reason` fields on the harness-repo mold copy were filled after the run. "
           "A recovered reply is not treated as the source that generated the mold.",
           "",
           "| Rule | Source tag | Default | Reason (derived after the run) | Logged evidence |",
           "|---|---|---|---|---|"]
    brief = ("R1 to R12 follow the written Week 2 brief, \"The worked example: Halden Trail\", "
             "not a policy page logged during the build. Not a default.")
    for rule in rules:
        tag = rule["source"]
        if tag.startswith("policy:"):
            ev = brief
        else:
            ev = evidence(tag, talk, {})
            if rule["id"] == "rosa.1.1":
                ev += " Directly supported by the recovered reply. The graded mold was not generated from it."
            if rule["id"] == "tomas.1.1":
                ev += " The recovered reply states the shipping rule, not the $250 approval limit. $250 is from the written brief."
            if rule["id"] == "sam.1.1":
                ev += " The recovered reply states the idempotency key only. The rest is from the written brief."
        out.append(f"| {rule['id']} | `{tag}` | {rule.get('is_default')} | {cell(rule.get('reason') or '', 80)} | {ev} |")
    gate_path = ROOT / "gate" / "halden-trail" / "1.json"
    if gate_path.exists():
        gate = json.loads(gate_path.read_text())
        out += ["", f"Halden gate record `gate/halden-trail/1.json`: passed={gate.get('passed')}, "
                f"{gate.get('checks')} checks. The generated Halden app did not pass this gate."]
    out += ["", "Halden Trail has no product repository and no release record from the graded build.", ""]
    return out


def examiner_section() -> list[str]:
    lines = ["## Checks and examiner", "",
             "The examiner is a different model from the builder. It writes checks from the mold only. "
             "Checks live outside the builder's working folder. Money checks run three times. "
             "Default gate bars are 70% of planted bugs and 85% of critical ones. "
             "Graded Larkspur runs were released after those bars were lowered; see CLAIMS.md.",
             "",
             "| Run | Version | Examiner model in checks file | Checks | Money checks | k | Kill rate | Critical kill | Uncovered rules |",
             "|---|---|---|---|---|---|---|---|---|"]
    for label, run in all_runs():
        short = run[:8] + "-" + run.split("-")[-1][-8:]
        gate_dir = ROOT / "records" / "gate" / short
        if not gate_dir.exists():
            continue
        for gate_path in sorted(gate_dir.glob("*.json")):
            gate = json.loads(gate_path.read_text())
            version = int(gate_path.stem)
            model = "not in gate record"
            checks_path = ROOT / "records" / "checks" / short / f"v{version}" / "checks.json"
            if checks_path.exists():
                model = json.loads(checks_path.read_text()).get("model") or model
            mut = gate.get("mutation") if isinstance(gate.get("mutation"), dict) else {}
            covered = set()
            if checks_path.exists():
                for case in json.loads(checks_path.read_text()).get("cases") or []:
                    covered.update(p.strip() for p in str(case.get("rule") or "").split(",") if p.strip())
            mold_guess = list((ROOT / "molds" / "larkspur-pantry").glob(f"*/v{version}.yaml"))
            mold_rules = []
            short_run = run.replace("-", "")[-8:]
            snap = ROOT / "molds" / "larkspur-pantry" / short_run / f"v{version}.yaml"
            if snap.exists():
                mold_rules = [r["id"] for r in yaml.safe_load(snap.read_text())["rules"]]
            elif mold_guess:
                mold_rules = [r["id"] for r in yaml.safe_load(mold_guess[0].read_text())["rules"]]
            missing = [rid for rid in mold_rules if rid not in covered] if mold_rules else (gate.get("uncovered_rules") or [])
            lines.append(f"| {label} | {version} | {model} | {gate.get('checks')} | {gate.get('money_checks')} | "
                         f"{gate.get('k')} | {mut.get('kill_rate')} | {mut.get('critical_kill_rate')} | "
                         f"{', '.join(missing) or 'none'} |")
    lines += ["",
              "What one check can miss: run 4 v2 `missing-2001` asserts approval at 2001 cents and feeds "
              "`reports_missing_item` already read. It does not test reading the customer's message. "
              "A surviving `drop_call` mutant means a missing service call can still ship.",
              ""]
    return lines


def larkspur_run(label: str, run: str, ledger: list[dict]) -> list[str]:
    short = run.replace("-", "")[-8:]
    repo = f"factory-larkspur-pantry-{short}"
    gate_dir = ROOT / "records" / "gate" / (run[:8] + "-" + run.split("-")[-1][-8:])
    talk = rows(ROOT / "conversations" / "larkspur-pantry" / f"{run}.jsonl")
    log = commits(repo)
    orders = {r["order_id"]: r["request_text"] for r in
              rows(ROOT / "conversations" / "larkspur-pantry" / "change-orders.jsonl") if r["run_id"] == run}
    out = ["", f"## {label.capitalize()} (`{run}`)", "", "### Releases to issue and ledger", ""]
    out += release_table("larkspur-pantry", run, repo, ledger)
    for v in (1, 2):
        sha = next(c["sha"] for c in log if c["message"].startswith(f"Mold v{v} "))
        text = gh_file(repo, "mold.yaml", sha)
        snap = ROOT / "molds" / "larkspur-pantry" / short / f"v{v}.yaml"
        snap.parent.mkdir(parents=True, exist_ok=True)
        snap.write_text(text)
        rules = fill_reasons(snap)
        found = passes(talk)
        best = max(range(len(found)), key=lambda i: (sum(said(r, found[i]) for r in rules), i))
        asked = [r for r in rules if r["source"].strip("[]").partition(":")[0] not in ("default", "change")]
        out += ["", f"Discovery pass {best + 1} of {len(found)}: {sum(said(r, found[best]) for r in asked)} of "
                f"{len(asked)} cited rules appear word for word in the row their tag points at.",
                "Reasons on this harness-repo mold copy were filled after the run from each source tag."]
        out += ["", f"### Mold v{v} (commit `{sha[:7]}`): where each rule came from", "",
                "| Rule | Source tag | Default | Reason | Logged evidence |", "|---|---|---|---|---|"]
        for rule in rules:
            out.append(f"| {rule['id']} | `{rule['source']}` | {rule.get('is_default')} | "
                       f"{cell(rule.get('reason') or '', 80)} | "
                       f"{evidence(rule['source'], found[best], orders)} |")
        cases = checks_for(repo, run, v)
        gate = json.loads((gate_dir / f"{v}.json").read_text())
        gate["version"] = v
        out += gate_section(rules, cases, gate)
    return out


def evidence_run(label: str, run: str) -> list[str]:
    out = ["", f"## {label} (`{run}`)", "",
           "Post-grade evidence run. Graded Larkspur records above are unchanged."]
    for product in ("halden-trail", "larkspur-pantry"):
        talk_path = ROOT / "conversations" / product / f"{run}.jsonl"
        if not talk_path.exists():
            continue
        talk = rows(talk_path)
        short = run[:8] + "-" + run.split("-")[-1][-8:]
        mold_path = ROOT / "molds" / product / short / "mold.yaml"
        if not mold_path.exists():
            mold_path = ROOT / "molds" / product / short / "mold.v1.yaml"
        out += ["", f"### {product}: conversation to mold", "",
                f"{sum(r.get('kind') == 'qa' for r in talk)} logged questions and answers in `{talk_path.relative_to(ROOT)}`."]
        if mold_path.exists():
            rules = fill_reasons(mold_path)
            found = passes(talk)
            best = max(range(len(found)), key=lambda i: (sum(said(r, found[i]) for r in rules), i))
            out += ["", "| Rule | Source tag | Default | Reason | Logged evidence |", "|---|---|---|---|---|"]
            for rule in rules:
                out.append(f"| {rule['id']} | `{rule['source']}` | {rule.get('is_default')} | "
                           f"{cell(rule.get('reason') or '', 80)} | {evidence(rule['source'], found[best], {})} |")
        ledger = rows(ROOT / "ledger" / f"{product}.jsonl")
        repo = f"factory-{product}-{run.replace('-', '')[-8:]}"
        try:
            out += ["", "### Releases to issue and ledger", ""]
            out += release_table(product, run, repo, ledger)
        except (subprocess.CalledProcessError, StopIteration, json.JSONDecodeError):
            out += ["", "No product repository commits were readable for this evidence run."]
        gate_dir = ROOT / "records" / "gate" / short
        if mold_path.exists() and gate_dir.exists():
            rules = yaml.safe_load(mold_path.read_text())["rules"]
            for gate_path in sorted(gate_dir.glob("*.json")):
                version = int(gate_path.stem)
                cases = local_checks(run, version) or []
                gate = json.loads(gate_path.read_text())
                gate["version"] = version
                out += gate_section(rules, cases, gate)
    return out


def main() -> None:
    for path in (ROOT / "molds").rglob("*.yaml"):
        fill_reasons(path)
    ledger = rows(ROOT / "ledger" / "larkspur-pantry.jsonl")
    out = ["# Traceability", "",
           "Generated by `python3 -m harness.trace`. It joins records the runs left behind. "
           "Ledger rows marked as added after the run are labelled. Reasons filled on harness-repo mold "
           "copies after the run are labelled.", ""]
    out += examiner_section()
    out += halden_section()
    for label, run in RUNS:
        out += larkspur_run(label, run, ledger)
    for label, run in extra_runs():
        out += evidence_run(label, run)
    (ROOT / "TRACE.md").write_text("\n".join(out) + "\n")


if __name__ == "__main__":
    main()
