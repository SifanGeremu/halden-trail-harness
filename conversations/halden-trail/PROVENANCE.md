# Where the Halden Trail rules come from

The harness did not save the question and answer text during the Halden Trail build; it saved only the list of
calls (`call-log.jsonl`). After the runs, the four questions and replies were recovered from the Sim Hours ATIF export
of run `01a27fc2-f92f-75f3-925b-d4f250cbefbf` and written to `sim-hours-record.jsonl`, with each event's sequence
number and previous-event hash. The harness did not use these replies to generate the mold.

## The persona rules against the replies

| Mold rule | Tag | What the logged answer supports | Not in that answer (in the written brief) |
|---|---|---|---|
| rosa.1.1 | `rosa:q1` | At least 70% of routine tickets closed without a person, and zero refunds that break the policy | nothing |
| tomas.1.1 | `tomas:q1` | Nothing: the reply states the shipping rule (R5), not an approval limit | The $250 approval limit |
| sam.1.1 | `sam:q1` | Idempotency key on every money call | Test mode, approval channel, help desk retries, repeated approval events |

## The other rules

R1 to R12 are tagged `policy:returns-policy-v1` and follow "The returns policy (version 1)" in the published Week 2
brief, "The worked example: Halden Trail". They are not defaults: they were copied from that brief. Empty `reason`
fields on the harness-repo mold copy were filled after the run from each source tag.
