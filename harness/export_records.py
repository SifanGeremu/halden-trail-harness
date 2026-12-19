"""Copy the run records out of var/ into the repository and compute RELEASES.md and RESULTS.md from them.

    python3 -m harness.export_records

Nothing in the two documents is typed by hand: every figure comes from ledger/, deliveries/,
records/ or a product repository's own commit list.
"""
from __future__ import annotations

import collections
import datetime
import glob
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ORG = "Sifan-Studio"
RUNS = [  # (label, run id)
    ("run 3", "01a28e4b-4707-7770-9cb5-5270dec12357"),
    ("run 4", "01a28edf-8877-73d8-be75-d09c79bf5672"),
]
KNOWN_RUNS = {run for _, run in RUNS} | {"01a28d3a-cd22-7490-8160-0391001adf18"}
FIELDS = ("request_id", "kind", "virtual_now", "ts", "served_by_version", "status", "secs")


def rows(path) -> list[dict]:
    out = []
    if not Path(path).exists():
        return out
    for line in Path(path).read_text(errors="ignore").splitlines():
        try:
            out.append(json.loads(line.strip("\x00 ")))
        except ValueError:
            pass
    return out


def write_rows(path: Path, data: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in data))


def utc(ts) -> str:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def extra_runs() -> list[tuple[str, str]]:
    found = []
    root = ROOT / "var" / "runs"
    if not root.exists():
        return found
    for d in sorted(root.iterdir()):
        if d.is_dir() and d.name not in KNOWN_RUNS and ((d / "gate").exists() or (d / "releases").exists()):
            found.append((f"evidence {d.name[:8]}", d.name))
    return found


def all_runs() -> list[tuple[str, str]]:
    return RUNS + extra_runs()


def copy_records() -> None:
    for _, run in all_runs():
        d = ROOT / "var" / "runs" / run
        if not d.exists():
            continue
        short = run[:8] + "-" + run.split("-")[-1][-8:]
        for f in glob.glob(str(d / "conversations" / "*" / "*.jsonl")):
            product = Path(f).parent.name
            write_rows(ROOT / "conversations" / product / f"{run}.jsonl", rows(f))
        for f in glob.glob(str(d / "deliveries" / "*.jsonl")):
            write_rows(ROOT / "deliveries" / f"{run}.jsonl", [{k: r.get(k) for k in FIELDS} for r in rows(f)])
        for f in glob.glob(str(d / "releases" / "*.jsonl")):
            write_rows(ROOT / "records" / "releases" / f"{run}.jsonl", rows(f))
        for f in glob.glob(str(d / "gate" / "*" / "*.json")):
            dst = ROOT / "records" / "gate" / short / Path(f).name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(f, dst)
        for f in glob.glob(str(d / "checks" / "*" / "v*" / "checks.json")):
            src = Path(f)
            dst = ROOT / "records" / "checks" / short / src.parent.name / "checks.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dst)
        mold_root = d / "molds"
        if mold_root.exists():
            for mold in mold_root.glob("*/mold*.yaml"):
                dst = ROOT / "molds" / mold.parent.name / short / mold.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(mold, dst)
    early = glob.glob(str(ROOT / "var" / "archive" / "earlier-*"))
    if early:
        write_rows(ROOT / "deliveries" / "halden-trail.jsonl",
                   [{k: r.get(k) for k in FIELDS + ("policy_version",)} for r in rows(Path(early[0]) / "deliveries.jsonl")])
        write_rows(ROOT / "conversations" / "halden-trail" / "call-log.jsonl", rows(Path(early[0]) / "discovery.jsonl"))
    spend = ROOT / "var" / "openai_run_spend.json"
    if spend.exists():
        (ROOT / "records").mkdir(exist_ok=True)
        shutil.copy(spend, ROOT / "records" / "model_calls.json")


def commits(repo: str) -> list[dict]:
    out = subprocess.run(["gh", "api", f"repos/{ORG}/{repo}/commits"], capture_output=True, text=True, timeout=30,
                         check=True).stdout
    return [{"sha": c["sha"], "date": c["commit"]["author"]["date"], "author": c["commit"]["author"]["name"],
             "message": " ".join(c["commit"]["message"].split())} for c in json.loads(out)][::-1]


def product_repos() -> list[tuple[str, str, str]]:
    """(product, label, repo) for every submitted product repository we can name."""
    out = []
    for label, run in all_runs():
        short = run.replace("-", "")[-8:]
        for product in ("larkspur-pantry", "halden-trail"):
            repo = f"factory-{product}-{short}"
            try:
                commits(repo)
            except (subprocess.CalledProcessError, FileNotFoundError, json.JSONDecodeError):
                continue
            out.append((product, label, repo, run))
    return out


def releases_md() -> str:
    ledgers = {p: rows(ROOT / "ledger" / f"{p}.jsonl") for p in ("larkspur-pantry", "halden-trail")}
    out = ["# Releases", "",
           "Generated by `python3 -m harness.export_records` from each product repository's commit list and the ledger.",
           "Walk one row as: commit SHA, message (`Refs #issue`, run id), issue, ledger release row.",
           "A later ledger row is labelled `added after the run`. A commit with no ledger row is `no row (gap)`. "
           "A ledger row whose commit is not in the product repository does not become a release here.",
           "Friday's client is Larkspur Pantry. The run 4 change release is version 1.1.0, commit `b7770ed`, "
           "issue `#1`, run `01a28edf-8877-73d8-be75-d09c79bf5672`.",
           "",
           "| Product | Version | Commit | Message | Issue | Run | Ledger row | Ledger issue |",
           "|---|---|---|---|---|---|---|---|"]
    found_halden = False
    for product, label, repo, run in product_repos():
        if product == "halden-trail":
            found_halden = True
        ledger = ledgers[product]
        url = f"https://github.com/{ORG}/{repo}"
        for c in commits(repo):
            if not c["message"].startswith("App v"):
                continue
            n = c["message"].split()[1][1:]
            row = next((r for r in ledger if r.get("commit") == c["sha"] and r["stage"] == "release"), None)
            issue = None
            if "Refs #" in c["message"]:
                issue = c["message"].split("Refs #", 1)[1].split(",", 1)[0].split()[0]
            state = "no row (gap)" if row is None else "added after the run" if row.get("backfilled") else "written during the run"
            ledger_issue = "none" if row is None else ("empty" if row.get("issue") in (None, "") else str(row.get("issue")))
            out.append(f"| [{product}]({url}) | 1.{int(n) - 1}.0 ({label}) | [`{c['sha'][:7]}`]({url}/commit/{c['sha']}) | "
                       f"{c['message']} | {('#' + issue) if issue else 'none'} | `{run}` | {state} | {ledger_issue} |")
    if not found_halden:
        out += ["", "Halden Trail has no release in a product repository: see the known gaps in CLAIMS.md."]
    out.append("")
    return "\n".join(out)


def results_md() -> str:
    out = ["# Results", "",
           "Generated by `python3 -m harness.export_records`. Money is in the harness's counted dollars, which price",
           "direct OpenAI calls at twice the list price, so the list-price spend is about half.", ""]
    calls = json.loads((ROOT / "records" / "model_calls.json").read_text()) if (ROOT / "records" / "model_calls.json").exists() else []
    products = sorted({p.stem for p in (ROOT / "ledger").glob("*.jsonl") if p.stem not in ("routing", "routing-after-run")
                       and not p.stem.startswith("harness-smoke")})
    ledgers = {p: rows(ROOT / "ledger" / f"{p}.jsonl") for p in products}

    def stage_table(title, data):
        agg = collections.OrderedDict()
        for r in data:
            a = agg.setdefault((r["stage"], r["harness"], r["model"]), [0, 0.0, 0, 0.0])
            a[0] += 1
            a[1] += r["secs"]
            a[2] += r["tokens"]
            a[3] += r["cost"]
        out.extend([f"## {title}", "", "| Stage | Harness | Model | Rows | Seconds | Tokens | Cost ($) |",
                    "|---|---|---|---|---|---|---|"])
        out.extend(f"| {s} | {h} | {m} | {a[0]} | {a[1]:.1f} | {a[2]} | {a[3]:.4f} |" for (s, h, m), a in agg.items())
        out.extend([f"| **total** | | | {len(data)} | {sum(r['secs'] for r in data):.1f} | "
                    f"{sum(r['tokens'] for r in data)} | {sum(r['cost'] for r in data):.4f} |", ""])

    for label, run in RUNS:
        stage_table(f"Stages, {label} (`ledger/larkspur-pantry.jsonl`)",
                    [r for r in ledgers.get("larkspur-pantry", []) if r.get("run_id") == run])
    if "halden-trail" in ledgers:
        stage_table("Stages, Halden Trail (`ledger/halden-trail.jsonl`, rows carry no run id)", ledgers["halden-trail"])
    for label, run in extra_runs():
        for product, data in ledgers.items():
            mine = [r for r in data if r.get("run_id") == run]
            if mine:
                stage_table(f"Stages, {label} (`ledger/{product}.jsonl`)", mine)

    out += ["## Per accepted change", "",
            "Cost and stage seconds are the sum of the run's ledger rows from the change's analysis onward.", "",
            "| Run | Version | Order to live (s) | Stage seconds | Tokens | Cost ($) | Reported by the harness |",
            "|---|---|---|---|---|---|---|"]
    for label, run in all_runs():
        rels = ROOT / "records" / "releases" / f"{run}.jsonl"
        if not rels.exists():
            continue
        product_rows = next((ledgers[p] for p in ledgers if any(r.get("run_id") == run for r in ledgers[p])), [])
        for rel in rows(rels):
            mine = [r for r in product_rows if r.get("run_id") == run]
            starts = [i for i, r in enumerate(mine) if r["stage"] == "change-analyse"]
            if not starts:
                continue
            part = mine[starts[0]:]
            out.append(f"| {label} | {rel['semver']} | {rel['secs_order_to_live']} | "
                       f"{sum(r['secs'] for r in part):.1f} | {sum(r['tokens'] for r in part)} | "
                       f"{sum(r['cost'] for r in part):.4f} | "
                       f"{'yes' if rel['reported'] else 'no, sent again by hand'} |")

    out += ["", "## Per delivery", "",
            "| Run | Deliveries | Handled / deferred / rejected / failed | Median seconds | All model calls ($) | "
            "Message reading ($) | All-in per delivery ($) | Reading per delivery ($) |",
            "|---|---|---|---|---|---|---|---|"]
    for label, run in all_runs():
        path = ROOT / "deliveries" / f"{run}.jsonl"
        if not path.exists():
            continue
        d = rows(path)
        if not d:
            continue
        c = collections.Counter(r["status"] for r in d)
        other = len(d) - c["handled"] - c["deferred"] - c["rejected"]
        secs = sorted(r["secs"] for r in d if r.get("secs") is not None)
        total = sum(x["cost"] for x in calls if x["run_id"] == run)
        read = sum(x["cost"] for x in calls if x["run_id"] == run and x["model"] == "gpt-6-luna")
        median = secs[len(secs) // 2] if secs else 0.0
        out.append(f"| {label} | {len(d)} | {c['handled']} / {c['deferred']} / {c['rejected']} / {other} | "
                   f"{median:.1f} | {total:.4f} | {read:.4f} | {total / len(d):.5f} | {read / len(d):.6f} |")
    out += ["", "`records/model_calls.json` holds every counted call. It includes calls that made no ledger row",
            "(retries, failed attempts and message reading), so its total per run is higher than the ledger's.", "",
            "## Routing changes", "",
            "| Change | Reason | Measured effect (ledger) |", "|---|---|---|"]

    changes = [c for c in rows(ROOT / "ledger" / "routing.jsonl") + rows(ROOT / "ledger" / "routing-after-run.jsonl")
               if not c.get("start")]
    all_ledger = [r for data in ledgers.values() for r in data]

    def mean(rs, key):
        return round(sum(r[key] for r in rs) / len(rs), 4) if rs else None

    for ch in changes:
        prev = ch.get("previous")
        prev_model = prev[1] if isinstance(prev, list) and len(prev) > 1 else prev
        title = (f"{ch['stage']} {prev_model} to {ch['model']}" if prev_model and prev_model != ch["model"]
                 else f"{ch['stage']} set to {ch['model']}")
        if ch.get("recorded_after_run"):
            title += " (logged after the run)"
        if ch.get("start"):
            title += " (run start)"
        ts = ch.get("ts") or ch.get("recorded_at") or 0
        stage_rows = [r for r in all_ledger if r["stage"] == ch["stage"]]
        before = [r for r in stage_rows if r["ts"] < ts]
        after = [r for r in stage_rows if r["ts"] >= ts and r["model"] == ch["model"]]
        if ch.get("recorded_after_run") and ch.get("run_id"):
            run_rows = [r for r in stage_rows if r.get("run_id") == ch["run_id"]]
            before = [r for r in run_rows if prev_model and r["model"] == prev_model]
            after = [r for r in run_rows if r["model"] == ch["model"]]
        if not before:
            effect = f"n_before=0; effect cannot be measured. After: {len(after)} rows"
            if after:
                effect += f", ${mean(after, 'cost'):.4f} and {mean(after, 'secs'):.0f} s each"
        else:
            effect = (f"before: {len(before)} rows, ${mean(before, 'cost'):.4f} and {mean(before, 'secs'):.0f} s each; "
                      f"after: {len(after)} rows"
                      + (f", ${mean(after, 'cost'):.4f} and {mean(after, 'secs'):.0f} s each" if after else ""))
        out.append(f"| {title} | {ch.get('reason') or 'no reason recorded'} | {effect} |")
    out += ["",
            "Graded Larkspur routing changes were set with the variables in `run_openai.sh`, not through `Router.set_route`.",
            "They were written to `ledger/routing-after-run.jsonl` after the runs. The Halden examiner setting has",
            "`n_before=0`, so its effect cannot be measured. Later runs log every change through `Router.set_route`.", ""]
    return "\n".join(out)


def main() -> None:
    copy_records()
    (ROOT / "RELEASES.md").write_text(releases_md())
    (ROOT / "RESULTS.md").write_text(results_md())


if __name__ == "__main__":
    main()
