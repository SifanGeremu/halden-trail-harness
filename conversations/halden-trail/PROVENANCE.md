# Where the Halden Trail rules come from

The harness did not save the question and answer text during the Halden Trail build; it saved only the list of
calls (`call-log.jsonl`). After the runs, the four questions and replies were recovered from the Sim Hours ATIF export
of run `01a27fc2-f92f-75f3-925b-d4f250cbefbf` and written to `sim-hours-record.jsonl`, with each event's sequence
number and previous-event hash. The harness did not use these replies to generate the mold. The mold was based on
the written Week 2 brief.

## What is directly supported, inferred, or a default

| Mold rule | Tag | Directly supported by the recovered reply | Inferred or taken from the written brief | Default? |
|---|---|---|---|---|
| rosa.1.1 | `rosa:q1` | At least 70% of routine tickets closed without a person, and zero refunds that break the policy | The mold wording "zero policy breaches" is a short form of that reply | No |
| tomas.1.1 | `tomas:q1` | Nothing about an approval limit. The reply states the shipping rule (R5) | The $250 approval limit, same as R10 in the brief | No |
| sam.1.1 | `sam:q1` | Idempotency key on every money call | Test mode, approval channel, help desk retries, repeated approval events | No |
| R1 to R12 | `policy:returns-policy-v1` | No logged policy page from the build | Copied from "The returns policy (version 1)" in the published Week 2 brief | No |

No Halden rule is marked `is_default: true`. Empty `reason` fields on the harness-repo mold copy were filled after
the run. Those reasons now say whether the recovered reply supports the rule or the written brief does.
