# Delivery harness

Takes a client's order from questions to a running, checked app, serves that app's traffic and ships a change while
it runs. It speaks Factory contract v1 over HTTPS or the Sim Hours relay. Built for Halden Trail, then run on
Larkspur Pantry.

- [DESIGN.md](DESIGN.md): how it works
- [RELEASES.md](RELEASES.md), [RESULTS.md](RESULTS.md): versions, cost and time, generated from the records
- [TRACE.md](TRACE.md): each rule to its logged answer, each release to its issue and ledger row, each rule to its checks
- [CLAIMS.md](CLAIMS.md): what is claimed, the file behind each claim, and the known gaps

## Start it

Needs Python 3.12 with `requests` and `PyJWT` (plus `cryptography` for publishing to GitHub).
Put secrets in `.env`, which is not committed:

```
SIMHOURS_RELAY_KEY=...            # or SIMHOURS_SECRET and PORT for HTTPS
OPENAI_API_KEY=...
GITHUB_APP_ID=...
GITHUB_APP_PRIVATE_KEY=...
GITHUB_OWNER=...                  # where product repositories are created
```

```bash
./run_openai.sh --check   # one tiny call per model
./run_openai.sh           # the front door, with the spending limits set in the script
python3 -m harness.resume <order_id>   # continue a build after a restart
python3 -m harness.export_records      # rebuild RELEASES.md, RESULTS.md and the record folders from var/
python3 -m harness.trace               # rebuild TRACE.md from conversations, molds, ledger and gate records
```

A file named `STOP` stops model calls and new money actions. See `harness/budget.py`.

## Coding harnesses and models

| Harness | What it is | Used for | Models |
|---|---|---|---|
| `api` | Direct model calls from `harness/llm.py` | Larkspur runs 3 and 4 | `gpt-6.1-sol` (discovery reading, builder), `gpt-6.1-terra` (examiner, reviewer), `gpt-6-luna` (reads customer messages) |
| `claude-code` | Claude Code as a subprocess | Halden Trail build | `claude-sonnet-5-5` (builder), `claude-opus-5-5` (examiner, reviewer) |

`run_openrouter.sh` runs the same `api` harness through OpenRouter.

## Tests

```bash
for f in test_*.py; do python3 -m unittest "$f"; done
```

## Reused code and help

- Libraries: the Python standard library, `requests`, `PyJWT`.
- Published ideas, implemented here: mutation testing (DeMillo et al. 1978), holdout checks (McCarthy 2026),
  blue-green release (Fowler 2010).
- The code was written with AI coding assistants (Claude Code), directed by Sifan Geremu.
- The harness repository was created by hand. Product repositories, issues and release commits are created by the harness GitHub App (`sifandev-delivery-harness[bot]`).
- `policy.py` and `app_template/reference/halden/` are the hand-specified Halden Trail rules from the worked
  example, not output of the pipeline.
