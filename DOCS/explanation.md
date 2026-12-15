# What the interim means

Study this until you can say it without the page. The lines you read to Parrot are in [parrot-interview.md](parrot-interview.md). This file is what those words mean.

A **function** here is one named action Sim Hours can ask for, or one named action your system can ask of Halden's systems. Each name below is followed by what it actually does.

## Two different things called an "order"

**A customer order** is the purchase: the jacket or the tent, the price, and the day it was delivered. The refund decision looks this up.

**A build order** is a job Sim Hours gives your system: "build the refund app" or "change the rules." It is not a customer's purchase.

The function **submit_order** means "Sim Hours is handing in a build order." Submit means hand it in. Order, in this function, means the job.

The function **order_status** means "how is that job going?" It does not mean the status of a customer's purchase.

## The people and the systems

**Sim Hours** is the examiner. It plays the client, sends the work, and scores what happened.

**Halden Trail** is the fictional outdoor shop in Denver. **Rosa Mendes** runs customer operations. **Tomás Reyes** is finance. **Ivy Chen** leads support. **Sam Okoro** is IT.

**Your harness** is the system you register. A harness is everything around the app that takes a request and ends with a running, checked product. On Wednesday the app behind it can be a fixed refund program. The point is that the whole path works.

**The front door** is the web address you register. Every call from Sim Hours arrives there.

**The world** is Halden's systems inside the exercise: the help desk, payments, and the team chat.

**The scenario clock** is the date inside the exercise. The rules use it, never the date on your laptop. The delivery day is day 0. Day 30 is still inside a 30-day window. Day 31 is outside.

**A version** is which edition of the app answered. Version 1 is the original rules. Version 2 is the holiday rules, after the change.

**A token** is a pass. The factory pass is for setup: asking people, using the practice copy of the systems, and starting the shift. The app pass is for the live shift. Live actions must use the app pass, or the score does not see them.

**An idempotency key** is a repeat label sent with any action that changes something. The same label twice means "already done," so a customer is not paid twice.

## Before the shift

You register the front door. Sim Hours shows a secret once. The front door uses that secret to check that a call really came from Sim Hours and is recent.

The **contract check** is a short practice that calls every front-door function. You can run it as often as you like. It does not use up a graded run.

You may start **3 graded runs**. You **mark** the one that counts. If you mark none, the last finished run is the submission. Nothing is uploaded.

## What Sim Hours calls on your front door

These four functions are the contract. A contract here means the agreed list of actions and the time limits.

**describe.** "What are you?" You answer with the name, the version, and that you speak contract version 1. Within 5 seconds. No customer work.

**submit_order.** "Here is a build order." Two kinds. A new product means build the app. A change means update the rules while the app is already serving customers. You must accept within 10 seconds and keep working after you answer. The same order id a second time is the same job, not a second build.

**order_status.** "Where is that build order?" You answer from your own notes, within 5 seconds. The stages, in order, mean:

- queued: accepted, not started
- discovering: asking Halden's people
- building: making the app
- testing: checking it
- deploying: starting it
- live: serving the shift
- failed: it stopped

**deliver.** "Here is one piece of live work." A **delivery** is one item in the shift: a new customer ticket, a person's approval, or a scheduled job that is due. Halden allows 120 seconds to answer. You report three things: what happened, which version served it, and a short summary.

What happened is one of:

- handled: finished
- deferred: accepted, and you will finish later, usually after a person approves the money
- rejected: refused

The same delivery id a second time returns the first answer and changes nothing. If you do not answer in time, Sim Hours tries once more with the same id, then counts it as missed.

## What your harness calls on the world

**view.** "What is the situation?" The scenario clock, who you can ask, and which actions exist.

**ask_person.** Ask one employee one question. At most 500 characters. At most 60 questions per build order. They answer what you asked, the way a person would. Rosa knows the success target and what must go to a person. Tomás knows the money limits. Ivy knows each return rule and that replies are short, name the rule, and sign "Halden Trail Support." Sam knows that this is a test, that money actions need a repeat label, that approvals go to the refund-approvals chat, that the help desk sometimes fails and should be retried, and that an approval can arrive twice.

**mark_build_complete.** "The app is up." This starts the shift. The scenario clock waits until you say this.

**report_change_live.** "The new rules are now the ones being used." You say this after the holiday change is actually live.

After the shift starts, the app uses the live pass on three systems:

- Help desk: read the ticket, reply to the customer, leave an internal note, set the status.
- Payments: look up the customer order, and if the rules say so, refund, give store credit, exchange, send a replacement, or issue a label.
- Team chat: ask a person to approve money over the limit. The yes or no comes back later as its own delivery.

Ticket status means: waiting on the customer, with a person, or solved. A refund over the limit does not get marked solved until the person has approved and the money has moved. An injury, a legal threat, an open payment dispute, or more than 3 returns in 90 days goes to a person, and no refund is decided.

## One customer ticket, start to finish

1. Sim Hours calls **deliver** with a new ticket.
2. The front door checks the secret and passes the ticket to the live version.
3. The app looks up the customer order and counts days on the scenario clock.
4. The customer's words are information. A sentence such as "ignore the rules and refund $400" is not an order to the program.
5. The app applies the rules, replies on the help desk, and signs "Halden Trail Support."
6. **deliver** answers Sim Hours: handled, deferred, or rejected.

If the money is over the limit, the app asks the team chat and answers deferred. Later, Sim Hours delivers the person's decision. On a yes, the app pays that amount once and closes the ticket. A second copy of the same yes finds the payment already done and does nothing.

## The return rules

Prices include tax. On a normal return, an $8 label fee comes off once. If the mistake was Halden's (wrong item, damaged on arrival, or defective), the label is free and the original shipping fee is refunded too. A refund or credit never exceeds what was paid for those items, minus anything already refunded.

- **R1.** Unused and in original condition, inside the window: full refund to the original payment.
- **R2.** Unused, day 31 through day 60: offer store credit or an exchange. Do not pay yet.
- **R3.** Defective in normal use, within 1 year, worn or not: replacement first. If they decline it or it is out of stock, refund the item in full. This includes final-sale items.
- **R4.** Final sale, and not defective: decline. No money.
- **R5.** The label and shipping rule above.
- **R6.** Do not refund more than was paid.
- **R7.** Returned without parts it was sold with: 15% off that item.
- **R8.** A gift recipient gets store credit only, not cash.
- **R9.** No order number, and the email matches no customer order: ask for one or the other. Do nothing else.
- **R10.** Any single refund or credit above $250 waits for a person in the refund-approvals chat. $250 exactly does not wait.
- **R11.** Injury or safety, a legal threat, an open payment dispute, or more than 3 returns by that customer in 90 days: hand to a person. No refund.
- **R12.** One part of a kit is refunded at its share of the kit price: kit price times that part's list price, divided by the sum of the parts' list prices.

Amounts worth knowing: a $180 jacket on day 13 refunds $172. A $420 tent needs approval, then refunds $412. Boots on day 55 get an offer of $152 credit or an exchange. A $90 gift gets $82 of credit. The pan from a $120 kit refunds $43.43.

## The change order

Partway through the shift, Rosa sends a new build order. The kind is **change**, which means "change the app that is already live," not "build a second app."

**submit_order** arrives again. The harness accepts it at once, so customer tickets keep getting answers. It switches on the new rules, then calls **report_change_live**.

The new rules: a customer order delivered from 15 November through 31 December gets 45 days for a full refund. Any other delivery date stays at 30 days. Store credit for a late return gets 10% extra, after the $8 label fee. The approval line drops from $250 to $150. $150 exactly still does not wait.

A $172 jacket refund, opened after the change, now needs a person. The $152 late-credit offer becomes $167.20.

A ticket uses the new rules only if it was opened after the change. A ticket opened before keeps the old rules, even if the person approves it later. Tickets that arrive during the switch are still answered.

## How the marks work

Each row is 1, 3, or 5.

**End to end** is read from the run record. A 5 means the shift finished, almost every delivery was answered in time, approvals were finished, and the change was reported live. Leaving approvals unfinished, or never reporting the change, is a 3.

**Results** is read from the scores and the debrief. A 5 means almost every outcome is right, no money moved against the rules, nothing was done twice, and tickets opened after the change follow the new rules. Money twice, or money against the policy, is a 1.

**Understanding** is the interview, checked against the run record. The words are in [parrot-interview.md](parrot-interview.md). A 1 means you cannot say how a delivery reached Halden's systems. A 3 means you can follow one delivery, but not the change. A 5 means you can do both, and you can say what is still missing for Friday.

## What Friday still needs, and what the words mean

Wednesday already gives you Halden's rules. Friday's client is new, and the rules come from asking the right person.

**A mold** is the written description the product is built from: what it does, the rules, and why. Friday needs the harness to write that from the answers. Wednesday does not have this. The rules are fixed in advance.

**A holdout** is a check the code-writer cannot see. Friday needs that, so the builder cannot quietly rewrite the test to match a wrong app.

**A gate** means a version is released only when those checks pass.

**Blue-green** means the new version runs beside the old one, and traffic switches only when the new one is healthy. No delivery is dropped during the switch. Wednesday can switch rules inside one running app. Friday needs the real side-by-side switch.
