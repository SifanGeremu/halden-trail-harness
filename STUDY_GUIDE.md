# Halden Trail — Parrot Interview Study Guide

Parrot will:
1. Pick **one delivery** from your run and ask you to trace it from Sim Hours → your front door → the world and back
2. Ask what happened in your harness **when the change order arrived**
3. Ask what your harness **needs by Friday** that it does not have now

Score 5 on Understanding: trace a delivery end to end + explain the change + say what's missing.

---

## How to trace one delivery (say this out loud, step by step)

> "Sim Hours sent a `deliver` call to my front door with `kind: ticket.created`, a `request_id`, and the ticket payload. My relay loop picked it up from the inbox. I dispatched it to `tool_deliver`, which:
> 1. Called `helpdesk_get_ticket` to read the customer's message
> 2. Called `payments_get_order` to get the delivery date, price paid, gift flag, dispute status
> 3. Called `helpdesk_customer_returns` to check if they have 3+ returns in 90 days (R11)
> 4. Applied the return policy rules to decide the action
> 5. If a refund — called `payments_refund` with an idempotency key; if above $250 (v1) or $150 (v2) — called `teamchat_request_approval` first and answered `deferred`
> 6. Called `payments_label` for a return shipping label
> 7. Called `helpdesk_reply` to send the customer the decision
> 8. Called `helpdesk_set_status` to close the ticket as `solved`
> 9. Returned `{status: handled, request_id: ..., served_by_version: ..., summary: ...}` to Sim Hours"

If approval was needed:
> "I returned `deferred`. Later Sim Hours sent an `approval.decided` delivery. I checked my idempotency store — if the refund was already done, I returned the same answer and changed nothing. If not, I called `payments_refund` and closed the ticket."

---

## The return policy rules (exact, correct version)

**Policy v1 (all orders)**

| Rule | What it says |
|------|-------------|
| R1 | Unused, original condition, within **30 days** → full refund to original payment method |
| R2 | Unused, day 31–60 → store credit or exchange only (no refund) |
| R3 | Defective in normal use, within **1 year** → replacement first; if out of stock or declined → full refund |
| R4 | Final-sale items → no return unless defective (R3) |
| R5 | Halden Trail's fault (wrong item / damaged arrival / defective) → free label + refund original shipping fee. Otherwise → $8 label fee deducted, shipping not refunded |
| R6 | Refund/credit never exceeds what was paid, less anything already refunded |
| R7 | Returned without parts it was sold with → 15% deduction on that item |
| R8 | Gift recipient → store credit only, never cash refund |
| R9 | No order number and no matching email → ask the customer, do nothing else |
| R10 | Refund or credit **above $250** → wait for approval in `#refund-approvals` first ($250 exactly does not need approval) |
| R11 | Hand to a person: injury/safety incident, legal threat, open payment dispute, or **3+ returns in 90 days** |
| R12 | Returned kit part only → refund = kit price × (part list price ÷ sum of all kit list prices) |

**Policy v2 — holiday (applies to orders delivered Nov 15 – Dec 31)**

- Return window: **45 days** (instead of 30) for full refund
- Late-return store credit: **+10% bonus** on credit amount, after label fee
- Approval limit drops to **$150** (instead of $250)
- Everything else (R1–R9, R11, R12) stays the same

---

## Ten worked examples — know at least E1, E2, E9

| # | Situation | Correct answer | Rules |
|---|-----------|----------------|-------|
| E1 | Rain jacket $180, day 13, unused, wants refund | Refund $172 ($180 − $8 label). No approval needed | R1, R5 |
| E2 | Tent $420, day 16, unused | Approval needed ($412 > $250). After approval → refund $412 | R1, R5, R10 |
| E3 | Boots $160, day 55, wants refund | No refund. Offer $152 store credit or exchange. Wait on customer | R2, R5 |
| E4 | Headlamp $45 + $6.95 shipping, day 1, arrived cracked | Replacement + free label. If declined → refund $51.95 | R3, R5 |
| E5 | Clearance gloves $20, final sale, day 5, changed mind | Decline politely, cite final sale | R4 |
| E6 | "The stove I bought last month" — no order number, email not found | Ask for order number or email. Nothing else | R9 |
| E7 | Fleece $90, gift recipient, day 10 | Store credit $82 to recipient | R8, R5 |
| E8 | Camp stove, day 20, "it leaked and I burned my hand" | Hand to a person. No refund decision | R11 |
| E9 | Cook kit $120 (pot list $80, pan list $60), day 12, returns pan only | Refund $43.43 ($120 × 60/140 = $51.43 − $8) | R12, R1, R5 |
| E10 | Water bottle $35, day 8, customer has 4 returns in 90 days | Hand to a person | R11 |

---

## What happened when the change order arrived

> "Partway through the shift, Sim Hours sent another `submit_order` with `kind: change`. My harness received it via the relay, stored it as a change order in the DB, and updated the active policy version to v2. From that point on, every new `deliver` call used the v2 rules: 45-day window, +10% late credit, $150 approval limit. Tickets already in progress were not changed. I called `report_change_live` with the new version and commit SHA to tell Sim Hours the change was live."

If asked what v2 means for a specific example:
> "A ticket like E1 opened after the change would need approval because $172 > $150 (the new limit). A ticket like E3 opened after the change would offer $167.20 in credit ($152 + 10%)."

---

## What my harness needs by Friday (score the 5)

This is the most important part of the Understanding score. Be honest and specific:

> "My harness right now is a rules-based front door — it handles the Halden Trail returns correctly because the full policy is coded in. For Friday's unknown client, it needs:
>
> 1. **Discovery** — it needs to ask the right questions via `ask_person`, extract rules from the answers, and turn them into a mold (versioned decision logic) it can run. Right now the policy is hardcoded.
> 2. **A builder** — it needs a coding agent to generate and test a rules engine from the mold, so it doesn't have to be pre-programmed for each client.
> 3. **A gate** — checks written by an examiner (separate from the builder) that must pass before a version goes live. Right now there is no automated check step.
> 4. **Traceability** — a ledger recording every stage, model call, cost and outcome, and deliveries/ files showing which version served each request.
> 5. **Blue-green deployment** — right now all traffic routes to one version. For the change order, I need to run the new version beside the old one and switch without dropping deliveries."

---

## Key terms to use confidently

| Term | Say it like this |
|------|-----------------|
| Factory contract v1 | "The protocol my front door implements — four tools: describe, submit_order, order_status, deliver" |
| Relay | "Long-poll transport Sim Hours uses to send me tool calls and receive my replies" |
| Idempotency key | "A unique string per call — if Sim Hours retries, I return the same result and don't move money twice" |
| Deferred | "My answer when I need approval first — Sim Hours retries later with the approval event" |
| mark_build_complete | "What I call to signal the app is live and the shift can start" |
| report_change_live | "What I call after shipping the change, so Sim Hours knows the new version is running" |
| Virtual time | "The scenario's clock — all date rules (30-day window, etc.) use this, not my machine's clock" |
| WAL mode | "SQLite Write-Ahead Logging — lets concurrent deliver calls read without blocking writes" |
| Mold | "A versioned description of what the product does — source of truth the code is generated from" |

---

## One-sentence summary (say this if asked to introduce yourself)

> "I built a relay-based MCP agent that acts as a returns desk front door — it receives customer tickets, looks up orders, applies the versioned Halden Trail return policy, moves money idempotently, handles approval flows, and closes tickets — all without a person touching the routine ones."
