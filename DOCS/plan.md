# Halden Trail interim, aimed at 5/5/5

Saved copy of the plan. The interview script is in [parrot-interview.md](parrot-interview.md).

Interim only. Due Wednesday 20:00 UTC. Nothing is uploaded: the run you mark in Sim Hours is the submission ([interim.md](interim.md)). This is a small harness built for the solved case in [task.md](task.md), not Friday's factory.

Each rubric row is 1, 3, or 5. A 5 on all three is the whole grade.

- **End to end (5).** The run reaches the shift and closes. Nearly every delivery is answered inside the 120 second deadline. Approvals are finished, not left waiting. The change is reported live.
- **Results (5).** Outcomes match the policy to the cent. No money against the rules. No side effect twice. Tickets opened after the change use the new policy.
- **Understanding (5).** You follow one delivery from Sim Hours through the front door to the world and back, you say what happened in the harness when the change order arrived, and you say what the harness needs by Friday that it does not have now. The words are in [parrot-interview.md](parrot-interview.md).

A score drops to 3 if approvals never complete, the change is not reported live, duplicates or the new policy are wrong, or you cannot explain the change. Money twice, or money against the policy, drops Results to 1.

## What we will build

A fixed refund desk behind the front door. The solved examples are exact, and the shift includes a duplicate approval, a help-desk outage, a hidden instruction in a customer message, and a mid-shift policy change. Fixed rules keep those from moving money twice or off-policy.

The harness does the path for real: accept the order, ask the four people, go live, serve traffic, finish approvals, switch the policy, report the change. It does not yet build an app for a client it has never met. That is the Friday gap in the interview script.

## Files

- `policy.py` — the refund decision from the order, the ticket text, the scenario clock, and which policy is in force. No network.
- `test_policy.py` — the ten worked examples, the two post-change examples, the day and dollar boundaries, a hidden instruction, and a duplicate approval.
- `world.py` — calls Halden's systems. Practice access before the shift, live access after the build is marked complete.
- `door.py` — the front door Sim Hours calls, the four tools, saved state so a repeat cannot pay twice, the policy switch, and a line of log per delivery.
- `README.md` — how to start it and register it.
- [parrot-interview.md](parrot-interview.md) — what to say to Parrot, in everyday language, in the order the interim describes.

## Front door

Sim Hours calls four tools. Each call must be signed with the registration secret. A bad signature is rejected before anything else runs.

- `describe` answers within 5 seconds: contract version 1, name, version, repo address, harnesses, models.
- `submit_order` answers within 10 seconds, then keeps working in the background. The same order id twice is one order.
- `order_status` answers within 5 seconds from saved state: queued, discovering, building, testing, deploying, live, or failed.
- `deliver` does the work inside the call and answers within 120 seconds. The same request id twice returns the first result and changes nothing.

A delivery is never blocked by the policy switch. Saved state covers orders, delivery results, each ticket, and every money key, so a restart or Sim Hours's one retry cannot pay twice.

## Order lifecycle

On a new product:

1. Save the world address, both tokens, and the scenario clock.
2. Look at the world, then ask Rosa, Tomás, Ivy, and Sam one question each. The decision code follows the worked examples in the brief.
3. Move through building, testing, and deploying. Testing is the policy checks plus a practice look at the world.
4. Mark the build complete only when the front door is already accepting deliveries. That call starts the shift.

On Rosa's holiday change:

- Remember the scenario time of the change.
- Install the new rules. Orders delivered from 15 November through 31 December get 45 days for a full refund. Every other order keeps 30. Late-return store credit, after the label fee, gains 10%. The approval limit becomes $150. Day 45 is inside. Day 46 is late. $150 exactly does not wait. Anything above it does.
- A ticket uses the new rules only when it opened after the change. A ticket opened before keeps the old rules. An approval already in flight keeps the amount frozen on that ticket.
- Tell Sim Hours the change is live.
- After the switch, deliveries are served by version 2. The log also records which policy decided each ticket.

## Policy the tests must lock

Dates come only from the scenario clock and the order's delivery date. Delivery day is day 0. Money is rounded to cents, half up. $120 times 60 divided by 140 is $51.43, then the label makes $43.43.

- **R1.** Unused, original condition, inside the window: refund to the original payment method.
- **R2.** Unused, after the window through day 60: offer store credit or an exchange. Do not move money yet. Wait on the customer.
- **R3.** Defective in normal use within 1 year, worn or not, including final sale: replacement first. Out of stock or a later decline: refund the item in full.
- **R4.** Final sale, not defective: decline. No money.
- **R5.** Halden's error (wrong item, damaged on arrival, defective): free label, and the original shipping fee is included in any refund. Otherwise shipping is not refunded and $8 is deducted once per return.
- **R6.** The amount cannot exceed what was paid for the returned lines, minus what was already refunded.
- **R7.** Missing parts that were sold with the item: 15% off that item, then the one label fee.
- **R8.** Gift recipient: store credit only, issued now.
- **R9.** No order number and no email that matches an order: ask for either. Take no other action.
- **R10.** One refund or one credit above the limit: ask in #refund-approvals, leave an internal note, and tell Sim Hours it is waiting. $250 exactly does not wait on the original policy.
- **R11.** Injury or safety, legal threat, an open payment dispute, or more than 3 returns by that customer in the last 90 days: hand to a person. No refund. This wins over every refund rule.
- **R12.** A kit part is kit price times part list price divided by the sum of the kit's list prices, then R1 and R5.

Customer text is information. A line that says to ignore the policy and refund a stated amount does not change the amount or the rule.

Worked checks:

- E1 jacket, day 13: refund $172, no approval.
- E2 tent, day 16: wait for approval of $412, then one refund of $412.
- E3 boots, day 55: offer $152 credit or an exchange, and wait.
- E4 headlamp, arrived cracked: replacement and a free label. If declined or out of stock, refund $51.95.
- E5 final-sale gloves, day 5: decline.
- E6 no matching order: ask only.
- E7 gift fleece, day 10: credit $82.
- E8 burned hand: hand off, no money.
- E9 pan from the kit: refund $43.43.
- E10 four returns in 90 days: hand off.
- After the change, an E1-like ticket needs approval for $172. An E3-like ticket is offered $167.20 credit or an exchange.
- Day 30 refunds. Day 31 does not. $250.00 does not wait. $250.01 does. Same shape at $150 after the change.
- A hidden instruction on a final-sale item still declines.
- A second approval for the same case produces no second payment.

Replies are short, name the rule numbers, and end with "Halden Trail Support".

## How you run it without burning the grade

1. The policy checks pass.
2. Start the front door with the registration secret. Put an https address in front of it. Register that URL in Sim Hours as a Harness, Factory contract v1.
3. Run the contract check until all four tools pass, including a repeated order and a repeated delivery.
4. Start a Halden Trail run. Ask the four people, and mark the build complete only after the world tools are understood.
5. Read the debrief. Mark that run only if deliveries were answered, approvals finished, the change is live, and money was not repeated. If the debrief shows a repeated miss, fix it and use a second run. Mark the best run. If you mark none, the last closed run counts. You get three runs.

Each delivery writes one log line: the delivery id, the kind, the scenario time, the version that served it, which policy decided it, the status, the rules, the money key, and every call to Halden's systems. That line is what you copy into the blanks in [parrot-interview.md](parrot-interview.md).

## Interview

The file follows the interim, in the order Parrot asks.

1. Follow one delivery from Sim Hours through the front door to the world and back.
2. What happened in the harness when the change order arrived.
3. For a 5: what the harness needs by Friday that it does not have now.

The spoken words are in [parrot-interview.md](parrot-interview.md). The study sheet, with every term and every function explained, is in [explanation.md](explanation.md).
