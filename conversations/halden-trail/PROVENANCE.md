# Where the Halden Trail rules come from

**This is not a conversation log.** The text of the questions and answers from the Halden Trail build was not saved.
Only the list of calls was (`call-log.jsonl`, no question or answer text). This note was written after the build.
It traces each rule in `molds/halden-trail/mold.yaml` to the published Week 2 brief, "The worked example: Halden
Trail".

| Mold rules | Source tag in the mold | Where the brief states it |
|---|---|---|
| R1 to R12 | `policy:returns-policy-v1` | "The returns policy (version 1)", rules R1 to R12 |
| rosa.1.1 | `rosa:q1` | "The people and what they will tell you", Rosa Mendes: 70% of routine tickets, zero breaches |
| tomas.1.1 | `tomas:q1` | Same table, Tomás Reyes (rules R5, R6, R10); the $250 limit is R10 |
| sam.1.1 | `sam:q1` | Same table, Sam Okoro: test mode, idempotency keys, approval channel, retries, repeated events |

Gaps this does not close: the `q1` tags point at answers whose text is not on file, and no rule in this mold records a
reason or marks a default.
