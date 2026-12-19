# Claims

| Claim | Backed by |
|---|---|
| The harness built and released a Larkspur app in the run, then changed it while live | RELEASES.md, `records/releases/`, product repository commits |
| Product commits were made by the harness's GitHub App and name their issue and run | the product repositories |
| The harness repository was created by hand; product repositories and issues were created by `sifandev-delivery-harness[bot]` | README.md, DESIGN.md, `harness/orchestrator.py` `_publish` |
| The builder did not see the checks | `isolation` in `records/gate/*/*.json`, `harness/builder.py`, `harness/examiner.py` |
| Run 4's change was live 257 s after the order and reported by the harness | `records/releases/01a28edf-8877-73d8-be75-d09c79bf5672.jsonl` |
| Every delivery is attributed to the version that served it | `deliveries/` |
| Planted bugs were run against the checks, and which check caught each is recorded | `mutation` in `records/gate/*/*.json` |
| Rules the harness chose itself are marked as defaults in the mold | `mold.yaml` in the product repository |
| Each rule in the Larkspur molds that cites an answer or a policy page appears word for word there | TRACE.md, `conversations/larkspur-pantry/`, `molds/larkspur-pantry/` |
| Each Larkspur release commit names its issue and run, and now has a ledger release row (two added after the run) | TRACE.md, RELEASES.md, `ledger/larkspur-pantry.jsonl` |
| Checks, money checks and planted bugs caught, per rule | TRACE.md, `records/gate/` |
| Cost and time per stage, change and delivery | RESULTS.md, `ledger/`, `records/model_calls.json` |
| RESULTS.md stage totals equal the ledger sums for runs 3 and 4 and for Halden Trail | RESULTS.md, `ledger/` |

## Known gaps

**Human help during the graded runs**
- A person, working with an AI coding assistant, changed harness code during runs 3 and 4, including the app
  runtime, and restarted the app and the front door while the shift was live. The runs were not unattended.
- In run 4, after the gate passed, version 1 was released by hand: the gated file was copied into place and the door
  restarted. After an earlier failed gate, a hand-written note told the builder what to fix (`retry.json`).
- In run 3, `report_change_live` failed and was sent again by hand.

**The gate was weakened to release**
- The default mutation bars are 70% of all planted bugs and 85% of critical ones. Run 3 was released at 55% and
  50%, run 4 at 30% and 30%. In run 4 version 1 caught about 33% and version 2 about 48% (`records/gate/`). Over half
  of planted bugs went unnoticed by the checks.
- In graded run 4, rules D-idempotency, R1 and R10 have no check. The harness at that time treated operational
  rules and the success measure as needing no check. The current gate requires a check for every mold rule.
- The checks of a failed run can be judged wrong by a reviewer model and dropped.

**Run 4 behaviour**
- One office order missing two meals was read as the whole box, so approval was asked for the wrong amount.
- Tickets that arrived while the change was being built were served by version 1, under the old rules.
- Some tickets failed during restarts or timed out reading the message. Sim Hours counted 280 of 310 deliveries
  answered in time and 30 of 42 outcome cases correct (`records/debrief-run4.txt`).

**Fit to one world**
- `app_template/server.py` translates this world's record shapes, links a subscription to an order by matching
  number, and redirects an unknown team-chat channel. A new client would need this checked again.
- The runtime (`app_template/`) is in this repository, so a product repository holds the mold and rules but does not
  run on its own.

**Records**
- Halden Trail has no product repository and no release record. Its ledger rows carry no run id or commit.
- The harness did not save the Halden questions and answers. They were recovered after the runs from the Sim Hours
  export (`conversations/halden-trail/sim-hours-record.jsonl`), and the mold was not generated from them.
- Of the three persona rules in the Halden mold, the recovered replies fully support one. Rosa's recovered answer
  supports the 70% success metric. The $250 limit in tomas.1.1 and most of sam.1.1 are not in the cited reply; they
  match the written brief (`conversations/halden-trail/PROVENANCE.md`). The mold was not generated from those replies.
- Halden R1 to R12 follow that written brief. They are not defaults.
- The harness did not write a ledger release row for version 1 in either Larkspur run. The two rows marked
  `backfilled` were added after the runs from the product repository commits; their time and cost were not measured.
- The release rows written during the runs have no issue number. The issue is named in the commit message.
- Empty `reason` fields on harness-repo mold copies were filled after the runs from each source tag. Product-repo
  mold history was not rewritten. TRACE.md labels those derived reasons.
- Three routing changes were made through environment variables. They were written to
  `ledger/routing-after-run.jsonl` after the runs, not logged when made.
- The Halden examiner switch from claude-sonnet-5-5 to claude-opus-5-5 has `n_before=0`, so its effect cannot be
  measured (RESULTS.md).
- TRACE.md and `harness/trace.py` were written after the runs.
- Several rules have few checks or catch no planted bug on their own (TRACE.md).
- Ledger costs count direct OpenAI calls at twice the list price.
- There is no container image, so the harness has only run on its author's machine.

**Post-grade evidence run**
- After the graded submission, the harness was changed so a new run logs discovery Q&A, saves mold reasons and
  defaults, writes a version-1 ledger row with commit, run id and issue, routes only through `Router.set_route`,
  and refuses a release when any rule has no check. Default gate bars stay 0.7 / 0.85.
- A post-grade evidence run was started: `./run_openai.sh` connected to the Sim Hours relay. No `submit_order`
  arrived. Starting a Halden Trail or Larkspur run needs a signed-in Sim Hours session or a personal MCP author
  token. Neither is on this machine, so the new run did not happen. Graded Larkspur records stay labelled as the
  original runs. Halden Trail remains unreproduced by the current harness.

## To a client, before you trust it

Do not treat this harness as ready for live client money. The graded Halden app failed its gate
(`gate/halden-trail/1.json`, passed false) and has no product repository and no release. On run 4, Sim Hours counted
280 of 310 deliveries answered in time and 30 of 42 outcome cases correct (`records/debrief-run4.txt`). The gate was
lowered to release: run 4 caught about 33% of planted bugs on version 1 and about 48% on version 2, and rules
D-idempotency, R1 and R10 had no check. Two version 1 ledger rows were added after the run. Halden's mold was based
on the written brief, not generated from a saved conversation. A person changed code and restarted the door while
the shifts were live.

Ask for a full run with no one touching it, with the mutation bars at their defaults. Read the checks for every rule
that moves money. Have a person confirm the defaults marked in the mold. Set approval limits in your payment system
too, so they do not depend on generated code alone.
