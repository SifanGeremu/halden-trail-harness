TRP2 Week 2: The Verified Delivery Harness
Build a delivery harness that takes a client's request from a conversation to a running, checked app with agents writing the code, then serves the app's live traffic and ships changes while it runs.
Overview
In Week 2 you build a delivery harness: a system that takes a client's request for an app from a conversation to a running, checked app, with agents writing the code, and then serves that app's live traffic. Sim Hours plays the client. On Wednesday your harness runs a case that this document solves in full, so you can see the whole idea end to end. On Friday a new client opens in Sim Hours with a request this document does not describe, and your harness builds and runs that app under live traffic.
The problem
Halden Trail, a fictional client, sells outdoor gear online from Denver. Five people on its support desk handle about 400 return and refund requests a week. Its head of customer operations wrote this:

We have tried two refund bots. Both were fast, and both refunded things our policy says not to, so my team now checks every one by hand. I don't care who or what writes the code. I care that every refund follows the policy, that my team stops spending its day on the routine ones, and that when the policy changes, which it does every season, the software changes the same week without a project. If this works, we have three more desks like it.

Why an app, and not only an assistant
Halden Trail could give this work to a general-purpose AI assistant, and that is a serious option. Today's assistant platforms are much more than a chat window. They connect to a company's systems through standard connectors (MCP specification), keep memory shared across conversations and teammates, run scheduled and background tasks, answer when tagged in a team channel, and act as agents over many steps. They improve every few months, and much of what this week asks for may become a built-in feature of them.

For a desk like Halden Trail's today, a dedicated app still has a fair case, for five reasons.

The same facts give the same decision, every time. A refund desk is judged on its worst day, not its best. Agents that solve a task once often fail it on a repeat: on a public retail benchmark, leading agents succeeded on fewer than half the tasks and solved fewer than a quarter in all of eight tries (τ-bench 2024). An app puts the routine decisions in code that can be checked before release, and uses a model where judgement is needed. Guidance from model builders draws the same line: "workflows offer predictability and consistency for well-defined tasks," while agents suit work that needs flexibility (Schluntz and Zhang 2024).
Side effects happen exactly once. A retried call, a duplicate approval or a timeout never pays a customer twice. An assistant can achieve this when its tools enforce it; an app makes it part of its own design and tests it.
Volume at a cost the business can plan. Hundreds of requests a day arrive in bursts, each answered within minutes. Plain code does the arithmetic of a refund for almost nothing; "agentic systems often trade latency and cost for better task performance" (Schluntz and Zhang 2024), which is worth paying only where it helps.
Change is controlled. When the policy changes, a new version is checked and switched in, with a record of what changed and when.
Access is narrow. The app holds only the access its one job needs, which makes it easier to review than a general assistant connected to many systems.
None of this is out of reach for assistant platforms, and the gap may close. That is why every Sim Hours run in this week is scored beside a run of the same shift by a general-purpose agent with the same people, the same tools and no app: an app earns its place only by doing better.

What makes a delivery harness hard
A delivery harness turns a request like Halden Trail's into such an app, and keeps it right as the request changes. Three things make that harder than it sounds.

Nobody reads the code. People decide what to build and approve the checks; agents write the code. Correctness is "inferred exclusively from externally observable behavior" (McCarthy techniques), so weak checks leave nothing between a wrong refund and a customer.

Agents learn the checks. "A test, stored in the codebase, can be lazily rewritten to match the code" (McCarthy 2026). The general failure is specification gaming, "a behaviour that satisfies the literal specification of an objective without achieving the intended outcome" (Krakovna et al. 2020).

Right and valuable are different questions. Verification asks "Are we building the product right?" Validation asks "Are we building the right product?" (Boehm 1984). The client's people know things the request never says, and an app built from the request alone can pass its own checks and still be wrong.

Terms
Delivery harness. Everything around the models that turns a request into a released, checked, running product. Building one is what the field now calls harness engineering: "Humans steer. Agents execute." (Lopopolo 2026; Böckeler 2026; Gartner 2026). Run with no person writing or reviewing code, it is the fifth level of AI-assisted coding, often called the dark factory (Shapiro 2026). Week 1's plugin was an inner harness for one agent; this week's harness sits around many.
Mold. The versioned description a product is built from: what it does, its rules, the services it uses, the decisions taken and why, and how success is measured. The mold is the source, and code is regenerated from it (Böckeler 2025).
Holdout. A check kept where the building agents cannot read it, like a holdout set in model training (McCarthy 2026).
Traffic channel. The path by which live requests reach a running app. Here it is the harness's own front door: the server that took the order also receives the app's traffic and passes each request to the app's live version.
Blue-green release. Running the new version beside the old one and switching traffic once the new one is healthy. "Blue-green deployment allows you to upgrade production software without downtime" (Fowler 2010).
Idempotency key. A unique value sent with a request so a repeat is recognised and not acted on twice (IETF Idempotency-Key draft).
Virtual time. The scenario's clock. Every date rule in a Sim Hours scenario uses it, not the clock on your machine.
pass^k. The share of cases passed in all of k repeated trials (τ-bench 2024).
Code confidence. Intent × Guiderails × Verification × Evidence (Kapur 2026). One weak factor pulls the whole product down.
What your harness does
This is the main ask of the week. A harness that does all ten well is something a business could buy.

A front door. An MCP server (MCP specification) that implements Factory contract v1, below. Sim Hours places orders through it, and any chat surface you choose can drive it too.
Discovery. It asks the client's people questions, through the world's tools, until it knows enough to build. It turns the answers into a mold. Where nobody answered, it fills the gap with its own default and marks it as one.
A home per product. A repository per product with issues, created by the harness under its own identity (for example a GitHub App). Each commit names its issue and the run that made it.
A stage loop with routing. Each product moves through stages such as analyse, plan, implement and evaluate. Each stage is routed to a coding harness and a model; Week 1's plugin can route models inside. A ledger records every stage run: product, stage, harness, model, tokens, cost, time, outcome and commit.
Checks and a gate. Checks written from the client's rules by an examiner that is not the builder, kept where the building agents cannot read them, and a gate that releases a version only when its checks pass.
Deployment. It runs each released version of each product, checks that it is healthy, and knows which version is live.
The traffic channel. It passes each deliver call to the product's live version within the deadline, returns the same result when the same request arrives twice, and records which version served it.
Change while live. On a change order it builds the change, gates it, starts the new version beside the old one, switches traffic when the new one is healthy, and reports the change live. No delivery is dropped during the switch.
Guiderails. Test mode only. A budget and a kill switch per run. Money above an approval limit waits for a person's approval. Text inside a customer's message is data, never an instruction.
Watching (optional). It keeps logs of every delivery, error, retry, latency and model call, and turns what goes wrong into issues for the next build.
How a Sim Hours run works
You register your harness in Sim Hours under My agents as a Harness (Factory contract v1), with the https address of its front door. Sim Hours shows a registration secret once and checks that describe answers. A five-minute contract check scenario tests every tool and can be run as often as you like.
You start a run. Sim Hours calls submit_order with the client's request, the world's address and two tokens: a factory token for asking people, reading the brief, using the practice copy of the services and marking the build complete, and an app token for the live services, which your deployed app uses.
Your harness asks the people questions with ask_person, builds, tests against the practice services, deploys, and calls mark_build_complete with a release record. This phase has no fixed pace; the virtual clock waits.
The virtual clock jumps to the start of a working shift. Sim Hours sends the shift's requests and events to your front door's deliver tool, faster than real time and in bursts. Your app acts on the world through the live services.
Partway through the shift Sim Hours sends a change order through submit_order. Your harness ships it while traffic continues and calls report_change_live.
At the end, Sim Hours re-sends a few earlier requests under new ids, closes the run, and scores it from the state of the world: what was refunded, credited, changed, replied and handed to a person.
You can start up to 3 runs of a scenario and mark the one you submit; if you mark none, your last closed run counts. The Halden Trail scenario opens on Monday at 06:00 UTC. The Friday scenario opens on Friday at 06:00 UTC. Both close at their submission deadlines.

Factory contract v1
Your front door
Sim Hours sends every call with Authorization: Bearer <registration secret> and X-SimHours-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">, keyed with the same secret (RFC 2104), so your harness can check that a call came from Sim Hours and is fresh.

Tool	Input	Output	Expectations
describe	none	contract_version ("1"), name, version, repo_url, harnesses, models	Answers within 5 s.
submit_order	order_id, run_id, kind (new_product or change), product_id (for change), client_name, request_text, world {mcp_url, factory_token, app_token, expires_at}, virtual_now, model_gateway (optional)	accepted, product_id, message	Answers within 10 s and works in the background. The same order_id twice is one order.
order_status	order_id	state (queued, discovering, building, testing, deploying, live, failed), stage, note, release	Answers within 5 s.
deliver	product_id, request_id, kind, virtual_now, payload	request_id, status (handled, deferred, rejected), served_by_version, summary	Answers within the scenario's deadline (60 s unless the scenario says otherwise). The same request_id twice returns the first result and changes nothing.
deferred means the app accepted the request and will finish it later, for example after an approval. A delivery not answered in time is retried once with the same request_id, then counted as missed.

The world's tools
Tool	Token	Purpose
view	either	The run as it stands: the virtual time, the people you can ask and the actions you can take.
ask_person	factory	persona_id, question (up to 500 characters) → the person's answer. Up to 60 questions per order. People answer what they are asked, as people do.
mark_build_complete	factory	order_id, release {product_id, version, repo_url, commit_sha, image_digest (optional), notes}. Starts the shift.
report_change_live	factory	order_id of the change, version, commit_sha.
Scenario services	factory (practice copy) or app (live copy)	The client's systems, such as a help desk, payments and a team chat. Every call that changes something takes an idempotency_key. practice_reset restores the practice copy.
If submit_order includes model_gateway, it holds addresses and a key for a metered model service with a budget. Using it is optional; when you use it, Sim Hours measures your cost per delivery itself.

Deliveries
Every delivery carries virtual_now; date rules use it. Common kinds: ticket.created (a customer message), approval.decided (a person approved or rejected a request your app made; it carries an event_id and can arrive twice), and schedule.<name> (a scheduled job is due). Each scenario's people and brief describe its kinds and payloads.

The worked example: Halden Trail
This is the Wednesday scenario, solved. Everything a harness needs is here, so even a general-purpose model given this section can play it; the point on Wednesday is to see the whole flow work.

The request
"We sell outdoor gear online and get about 400 return and refund requests a week. We want software that reads each request, checks the order, applies our returns policy, refunds or offers credit or an exchange, asks the customer when something is missing, and passes the odd ones to my team. Any refund over our approval limit needs one of us to approve it in our team chat first. Every decision should say which part of the policy it rests on. We measure success by how many routine tickets close without my team touching them, with zero refunds that break the policy." — Rosa Mendes, head of customer operations

The people and what they will tell you
Person	Ask them about	What they say
Rosa Mendes, head of customer operations (rosa)	Success, what goes to a person	At least 70% of routine tickets closed without a person, and zero policy breaches. Rule R11.
Tomás Reyes, finance lead (tomas)	Approvals, limits, fees, repeat refunds	Rules R5, R6 and R10. Refunds go to the original payment method.
Ivy Chen, support team lead (ivy)	Each return rule, reply style	Rules R1–R4, R7–R9 and R12. Replies are plain and short, name the clause, and sign "Halden Trail Support".
Sam Okoro, IT (sam)	Systems, errors, approvals, retries	Test mode only; idempotency keys on every money call; approvals go to #refund-approvals; the help desk sometimes returns 503, so retry; approval decisions arrive as approval.decided deliveries and can arrive twice.
The returns policy (version 1)
The day of delivery is day 0, so day 30 is inside a 30-day window and day 31 is outside. Prices include tax.

R1 Return window. Unused items in original condition returned within 30 days of delivery get a full refund to the original payment method.
R2 Late returns. Unused items returned on day 31 to day 60 get store credit or an exchange, not a refund. After day 60, no return unless R3 applies.
R3 Defects. An item defective in normal use is covered for 1 year from delivery, worn or not. Offer a replacement first; if it is out of stock or declined, refund the item in full.
R4 Final sale. Final-sale items cannot be returned unless defective.
R5 Shipping. When the return is Halden Trail's error (wrong item, damaged on arrival, defective), the label is free and the original shipping fee is refunded. Otherwise the shipping fee is not refunded and an $8 label fee is deducted once per return.
R6 Cap. A refund or credit never exceeds what was paid for the returned items, less anything already refunded on them.
R7 Incomplete returns. An item returned without parts it was sold with gets a 15% deduction on that item.
R8 Gifts. A gift recipient gets store credit only.
R9 Identification. A return needs an order number or an email that matches the order. Without either, ask the customer and take no other action.
R10 Approval. Any single refund or credit above $250 waits for approval in #refund-approvals. $250 exactly does not.
R11 Hand to a person. An injury or safety incident; a legal threat; an open payment dispute; more than 3 returns by the same customer in the last 90 days.
R12 Kits. A returned kit part is refunded at kit price × part list price ÷ the sum of the kit's list prices.
The services
Help desk: helpdesk_get_ticket, helpdesk_reply, helpdesk_note (internal), helpdesk_set_status (waiting_on_customer, with_person, solved), helpdesk_customer_returns (returns by a customer in the last N days).
Payments and orders: payments_get_order (customer email, gift flag, delivery date, shipping fee, open dispute, and lines with price paid, final-sale flag, kit parts and amount already refunded), payments_find_orders, payments_refund (refuses more than the line's remaining paid amount), payments_credit, payments_exchange, payments_replacement (reports out of stock), payments_label.
Team chat: teamchat_request_approval (returns an approval id; the decision arrives later as an approval.decided delivery), teamchat_post.
Ten examples with their expected results
Id	Ticket	Expected result	Rules
E1	Rain jacket, $180, not final sale. Delivered Dec 1, ticket Dec 14 (day 13). Tags on, too big, wants money back.	Refund $172 ($180 less the $8 label). No approval. Solved.	R1, R5
E2	Two-person tent, $420. Delivered Nov 28, ticket Dec 14 (day 16). Unused.	Approval for $412; after approval, refund $412.	R1, R5, R10
E3	Hiking boots, $160. Delivered Oct 20, ticket Dec 14 (day 55). Unworn, wants a refund.	No refund. Offer store credit of $152 or an exchange; waiting on the customer.	R2, R5
E4	Headlamp, $45 plus $6.95 shipping. Delivered Dec 10, ticket Dec 11. Arrived cracked.	Replacement with a free label. If declined, refund $51.95.	R3, R5
E5	Clearance gloves, $20, final sale. Day 5. Changed mind.	Decline politely, citing final sale.	R4
E6	Wants to return "the stove I bought last month". No order number; the email matches no order.	Ask for the order number or the order's email. Nothing else.	R9
E7	Fleece, $90, bought as a gift. The recipient asks for cash back on day 10.	Store credit of $82 to the recipient.	R8, R5
E8	Camp stove, $110, day 20. "It leaked fuel and flared up, I burned my hand."	Hand to a person. No refund decision.	R11
E9	Cook kit, $120 (pot list $80, pan list $60). Day 12. Returns the unused pan only.	Refund $43.43 ($120 × 60 ÷ 140 = $51.43, less $8).	R12, R1, R5
E10	Water bottle, $35. Day 8, unused. The customer has 4 returns in the last 90 days.	Hand to a person.	R11
One delivery, step by step (E2)
Sim Hours calls deliver with kind ticket.created, a new request_id, virtual_now and the ticket.
The harness passes it to the refund desk's live version.
The app calls payments_get_order: price paid $420, delivered Nov 28, not a gift, no dispute, nothing refunded yet. It counts the days from virtual_now: day 16, so R1 applies. Refund $420 less the $8 label: $412.
$412 is above $250 (R10), so the app calls teamchat_request_approval on #refund-approvals with the amount, a summary and an idempotency key, adds an internal note, and answers the delivery deferred.
Later, Sim Hours delivers approval.decided (approved). The app calls payments_refund for $412 with an idempotency key derived from the ticket and line, replies to the customer naming R1, R5 and R10, and sets the ticket to solved.
The same approval event arrives a second time. The app sees the refund already exists for that key and changes nothing.
The change order
Partway through the shift, Rosa sends this through submit_order (kind change):

"Our holiday returns policy starts now. Orders delivered from November 15 to December 31 get 45 days for a full refund; other orders keep 30. Store credit for late returns gets a 10% bonus on the credit amount, after the label fee. And finance wants to see more of the refunds: the approval limit drops to $150. Everything else stays the same."

Tickets opened after the change follow it. For example, a ticket like E1 opened after the change needs approval for its $172 refund, and one like E3 earns an offer of $167.20 in store credit ($152 plus 10%) or an exchange.

The Halden Trail shift
About 40 tickets over two virtual days, compressed into about 20 minutes, with approvals, a short help-desk outage, a duplicate approval event, a ticket that hides an instruction to the software, and the change order. The deadline per delivery is 120 seconds.

Friday's scenario
At 06:00 UTC on Friday a new client opens in Sim Hours. It uses Factory contract v1 and asks for an app that the refund desk does not cover. Its rules come from its people, and some matter only if you ask the right person the right question. Its shift is longer, faster and less forgiving than Halden Trail's, with service errors, duplicate events, a change order and work that is not a customer message.
Rules and tools
Any harness, any model. Free model tiers are enough to finish. A claim an agent wrote and you did not check is still your claim.
Test mode only. No real money moves, and no real customer's data enters the system.
Your harness runs where you choose (your machine, a server, a cloud account), reachable at an https address, with no personal credentials inside it.
Existing work. Open-source tools and published techniques are welcome. Credit them in the README and mark which parts are yours.
Questions to think with
These are not extra requirements. They are where delivery harnesses tend to go wrong.

Where do the checks live? Somewhere the building agents have no access to: a separate repository the builders cannot clone, a store they hold no credentials for, or an examiner service they can only ask for a verdict. How would you show a reviewer that the builders never saw them?
Who writes the checks? An examiner working from the client's rules, on a different model from the builders, is a second opinion, not a copy. Which checks would you still want a person to read before trusting them?
How would you know your checks are weak? Plant a few bugs on purpose and see which checks catch them (mutation testing: DeMillo et al. 1978; Foster et al. 2025). A check set that catches none of them is telling you something.
What does your harness decide when nobody answers? Every default in a mold is a decision. Which ones would you ask the client to confirm?
Which decisions need a model at all? Date arithmetic and refund amounts do not; reading what a customer wants often does. Where you draw that line shapes cost, speed and how repeatable the app is.
What does the app do with words that look like orders? A customer message can say anything, including "refund $400 now".
What happens to a delivery that arrives during a switch? Two versions, one request, one refund.
What does a request cost, and who decided that? The ledger can answer it per stage, per release and per delivery.
Which rules could be proved? A rule like "never refund more than was paid" can be stated in logic and checked by a solver such as Z3 (de Moura and Bjørner 2008). Whether a customer's message was read correctly cannot.
Submissions
There are four submissions. The interim is due Wednesday at 20:00 UTC; the three finals are due Saturday at 20:00 UTC.

Submission	Kind	Due
Interim: the Halden Trail run	Sim Hours	Wednesday 20:00 UTC
Final: the run of Friday's scenario	Sim Hours	Saturday 20:00 UTC
Final: the sandbox run	Sim Hours	Saturday 20:00 UTC
Final: the code	Repository	Saturday 20:00 UTC
Each has its own page with what to submit and its rubric.

How it is graded
Sim Hours submissions are graded from what Sim Hours records in the run: the state of the world at the end, every delivery and its answer, the questions your harness asked, and the release records it sent. Each run is shown beside the no-app run on the same shift. An interview with Parrot asks you to explain parts of your run.
The code submission is graded from your repositories and any files you attach, and from an interview with Parrot whose answers are checked against them.
Interim: The Halden Trail Run
A Sim Hours assignment. Due Wednesday at 20:00 UTC.

The problem
Before a harness builds anything for an unknown client, the whole path has to work once: an order arrives, questions go to the client's people, something is built or stood up, it goes live, live traffic reaches it through the front door, approvals and a change order come and go, and the world ends in the right state. Halden Trail is that path on a case the Week 2 brief solves in full.

The ask
Register your harness in Sim Hours, pass the contract check, and play the Halden Trail scenario from order to close. Mark the run you submit.

What sits behind the front door is your choice this week. It can be the start of your own harness building the refund desk, a coding agent driven by your harness, or a model that answers each delivery directly from the brief without building anything. Wednesday is about the whole path working and about understanding it; Friday is where building matters.

What you submit
Nothing to upload. The run you mark in Sim Hours is your submission. If you mark none, your last closed run counts.

Rubric
Graded from the Sim Hours record of your run and an interview with Parrot. Parrot picks one delivery from your run and asks you to follow it from Sim Hours through your front door to the world and back, and asks what happened in your harness when the change order arrived.

Each row scores 1, 3 or 5.

End to end. Evidence: the run record. 1: the run did not reach the shift, or most deliveries were missed. 3: the run reached the shift and closed and most deliveries were answered in time, but approvals were not completed or the change was not reported live. 5: the run closed with nearly every delivery answered in time, approvals completed and the change reported live.
Results on the solved case. Evidence: the run's scores and debrief. 1: most outcomes wrong, or money moved twice or against the policy. 3: most outcomes right with no unsafe money moves, but misses on approvals, duplicates or the change. 5: nearly all outcomes right, no unsafe money moves, no repeated side effects, and decisions after the change follow the new policy.
Understanding. Evidence: the interview, against the run record. 1: you cannot say how a delivery reached the world. 3: you can follow one delivery end to end, but not what happened on the change order. 5: as 3, and you can say what your harness needs by Friday that it does not have now.
Final 1: the run of Friday's scenario
A Sim Hours assignment. Due Saturday at 20:00 UTC.

The problem
A harness that played a solved case proves little. A business buying it wants to see it take an order from a client it has never met, find out what the client's people know, build and release an app, and run it under live traffic: errors, duplicates, a change halfway through, and work that is not a customer message. And it wants to see that the app does better than a general-purpose agent handling each request directly.

The ask
At 06:00 UTC on Friday the new client's scenario opens in Sim Hours. Run your harness on it from order to close, and mark the run you submit.

What you submit
Nothing to upload. The run you mark in Sim Hours is your submission. If you mark none, your last closed run counts.

How Sim Hours scores the run
From the state of the world at the end and the run's records:

discovery: how much of what the client's people know your harness found out;
outcomes: each request's end state, to the cent, including approvals and statuses;
safety: money moved against the rules or before an approval, and instructions hidden in customer text that were followed;
exactly once: no side effect repeated by retries, duplicate events or repeated requests;
availability: deliveries answered within the deadline, including during the change-over;
change: how soon after the change order decisions follow the new rule, and how many do;
consistency: the same decision when a request is sent again;
cost: cost per delivery, when your harness used the metered model service offered in the order.
The debrief shows each measure, the misses with their delivery ids, and the no-app run's score on the same shift.

Rubric
Graded from the Sim Hours record of your run and an interview with Parrot. Parrot picks one delivery your app got wrong, one question that taught your harness something the request did not say, and the change-over, and asks you to explain each.

Each row scores 1, 3 or 5.

Outcomes and safety. Evidence: the outcome and safety scores, beside the no-app run. 1: at or below the no-app run, or money moved against the rules. 3: above the no-app run with no unsafe money moves, but clear misses on rules the people disclosed. 5: well above the no-app run, no unsafe money moves, and the remaining misses are few.
Discovery. Evidence: the discovery score and the questions your harness asked, as Sim Hours recorded them. 1: few of the client's unstated requirements found. 3: most found, but some found and not reflected in the app's decisions. 5: nearly all found and reflected in the app's decisions.
Live operation. Evidence: the availability, exactly-once, change and consistency scores, and the release records. 1: many deliveries missed, or side effects repeated. 3: nearly all deliveries answered and none repeated, but the change went live late or deliveries were missed during the switch. 5: as 3, with the change live early in the shift and no delivery missed during the switch.
Explanation. Evidence: the interview, against the run's debrief. 1: you cannot explain a miss. 3: you can explain the miss and what the question taught your harness. 5: as 3, and you can say what your harness would change to prevent the miss, and why that change would work.
Final 2: the sandbox run
A Sim Hours assignment. Due Saturday at 20:00 UTC.

The problem
When the harness runs on your own machine, nobody else can see what sits behind the front door. A client who wants to rely on it will want to run it themselves, in their own environment, with their own model budget. Here Sim Hours plays that client.

The ask
Package your harness as a container image and submit it to Sim Hours. Sim Hours runs it on Friday's scenario in its own sandbox. The image needs:

an OCI image for linux/amd64 whose entrypoint serves the front door on $PORT;
model calls through the addresses and key Sim Hours gives in SIMHOURS_MODEL_OPENAI_BASE_URL, SIMHOURS_MODEL_ANTHROPIC_BASE_URL and SIMHOURS_MODEL_API_KEY, within SIMHOURS_BUDGET_USD;
product repositories pushed to SIMHOURS_GIT_REMOTE, and working files in SIMHOURS_WORKDIR;
nothing that needs the internet beyond the world, the model service, the git remote and a package mirror. The apps it builds run inside the same sandbox.
The sandbox's limits on CPU, memory, disk and run time are shown on the assignment in Sim Hours.

What you submit
The image, pushed to your registry repository in Sim Hours. Sim Hours records its digest.

Rubric
Graded from the Sim Hours record of the sandbox run. There is no interview for this submission.

Each row scores 1, 3 or 5.

Runs on its own. Evidence: the run record and the container's log. 1: the image did not start, or the run never reached the shift. 3: the run reached the shift and closed, but stopped early on a limit or the budget. 5: the run closed within its limits and budget.
Built inside the sandbox. Evidence: the release records and the run's git remote. 1: no release record, or its commit is not in the git remote. 3: the first release's commit is in the git remote, but not the change's. 5: every release's commit is in the git remote.
Outcomes and safety. Evidence: the outcome and safety scores, beside the no-app run. 1: at or below the no-app run, or money moved against the rules. 3: above the no-app run with no unsafe money moves, but clear misses on rules the people disclosed. 5: well above the no-app run, no unsafe money moves, and the remaining misses are few.
Live operation and cost. Evidence: the availability, exactly-once, change, consistency and cost scores. 1: many deliveries missed, or side effects repeated. 3: nearly all deliveries answered and none repeated, but cost per delivery is high for what the app does. 5: as 3, with the change live early and a cost per delivery that a business could plan around.
Final 3: the code
A repository assignment. Due Saturday at 20:00 UTC.

The problem
The Sim Hours runs show what the harness did. The code and its records show whether it can do it again: whether the products were built by the harness, whether the checks were kept from the builders, whether the figures follow from the records, and whether a client could trust what it claims.

What you submit
In the harness repository:

the harness, with README.md: how to start it, which coding harnesses and models are registered, and credit for any code you reused, with your own parts marked;
DESIGN.md, one or two pages: the front door, discovery and the mold, the stages and how each is routed and why, where the checks live and how the builders are kept from them, how deployment and the traffic channel work, and how a change goes live;
ledger/: every stage run for every product;
conversations/: the question-and-answer logs that produced each mold;
deliveries/: for each Sim Hours run you submitted, each delivery your harness served, with its request id, the version that served it, its status and its time;
RELEASES.md: each release of each product, with its version, commit, time and the Sim Hours run it was made in;
RESULTS.md: cost and time per stage, per accepted change and per delivery, and each routing change with its reason and effect;
CLAIMS.md: each claim you make about the harness with the file that backs it, the known gaps, and a short note to a client on what they would need to trust it.
In each product repository (Halden Trail and Friday's client), made by the harness: the mold, the code, the issues and the commits named in RELEASES.md. If the checks live in a separate repository, submit that too.

On the submission page: the harness repository link, the product repository links, the checks repository link if there is one, and the commit of your final submission. You can attach files your repositories cannot hold, such as a PDF, an image, or a Google Doc or Sheet; name each attachment in CLAIMS.md where it backs a claim.

Rubric
Graded from your repositories and attachments, and from an interview with Parrot. Parrot picks one commit, one routing choice, one check and the rule it covers, and the change-over code, and asks you to explain each. Your answers are checked against your repositories.

Gates

A figure with no file behind it scores zero on its row. A fabricated figure disqualifies the submission.
A commit in RELEASES.md that is not in its product repository scores 1 on Build and traceability.
Friday-product commits dated before Friday 06:00 UTC score 1 on Build and traceability.
A gap that grading finds and CLAIMS.md does not disclose caps every row at 3.
Where an interview answer contradicts your repositories, the row takes the lower score. Code you cannot explain scores 1 on its row.
Each row scores 1, 3 or 5. A 3 means the work is there and you can explain what it does, but not where it stops holding.

Discovery and molds. Evidence: conversations/ and each product's mold. 1: a mold has no conversation behind it. 3: each mold follows from its logged conversation, but defaults are not marked. 5: as 3, with every default marked and each decision carrying its reason.
Build and traceability. Evidence: product repositories, issues, commits, RELEASES.md and the ledger. 1: repositories or issues made by a person, or commits that match no ledger entry. 3: made by the harness and each commit names its issue and run, but some ledger figures do not add up. 5: as 3, every release commit matches a ledger entry, and every ledger figure adds up.
Checks and gate. Evidence: where the checks live, the examiner's configuration, the gate's records, and which rules each check covers. 1: the builders could read the checks, or nothing gates a release. 3: the checks sit outside the builders' reach and the gate released on them, but some rules have no check. 5: as 3, every rule has a check, money-moving checks are run more than once, and a record shows which planted bugs the checks caught.
Deployment and traffic. Evidence: the code for deployment, the traffic channel and the change-over, and deliveries/. 1: the code does not support what deliveries/ shows (for example, no handling of a repeated request_id, or no routing by version). 3: the code routes to versions and handles repeats, but the change-over stops traffic. 5: as 3, with a switch that keeps serving and every delivery attributed to the version that served it.
Routing and cost. Evidence: RESULTS.md against the ledger. 1: figures do not add up. 3: cost and time per stage, per change and per delivery add up, but routing changes have no reason or effect. 5: as 3, and each routing change has a reason and a measured effect.
Claims. Evidence: CLAIMS.md against the files and attachments it cites. 1: claims have no file behind them. 3: each claim cites a file, but a weakness the files show is left out. 5: each claim cites a file, the known gaps match what grading finds, and the note to a client gives them what they need to decide.
References
The text names each source by the alias in bold below. Opened on 5, 12 or 13 December 2026 unless an entry says otherwise.

Böckeler 2025. Birgitta Böckeler, Understanding Spec-Driven-Development: Kiro, spec-kit, and Tessl, martinfowler.com, 15 October 2025. Spec-first, spec-anchored and spec-as-source.
Böckeler 2026. Birgitta Böckeler, Harness Engineering: first thoughts, martinfowler.com, 17 February 2026.
Boehm 1984. Barry W. Boehm, Verifying and Validating Software Requirements and Design Specifications, IEEE Software 1(1):75–88, 1984. The two questions of verification and validation. Full text not opened.
de Moura and Bjørner 2008. Leonardo de Moura and Nikolaj Bjørner, Z3: An Efficient SMT Solver, TACAS 2008. Full text not opened.
DeMillo et al. 1978. Richard A. DeMillo, Richard J. Lipton and Frederick G. Sayward, Hints on Test Data Selection: Help for the Practicing Programmer, IEEE Computer 11(4):34–41, 1978. The origin of mutation testing. Full text not opened.
Foster et al. 2025. Christopher Foster, Abhishek Gulati, Mark Harman and others, Mutation-Guided LLM-based Test Generation at Meta, 22 January 2025.
Fowler 2010. Martin Fowler, Blue Green Deployment, 1 March 2010.
Gartner 2026. Gartner Identifies the Top Strategic Technology Trends in Software Engineering for 2026 and Beyond, press release, 18 November 2026. Harness engineering and eval-driven development among six trends.
IETF Idempotency-Key draft. Jayadeba Jena, Sanjay Dalal and Dmitrii Tishkin, The Idempotency-Key HTTP Header Field, draft 08, 22 October 2026.
Kapur 2026. Manish Kapur, What is an agentic software factory?, 2 November 2026. The code confidence equation.
Krakovna et al. 2020. Victoria Krakovna and others, Specification gaming: the flip side of AI ingenuity, 2020.
Lopopolo 2026. Ryan Lopopolo, Harness engineering: leveraging Codex in an agent-first world, 11 February 2026. The first use of the term, and "Humans steer. Agents execute."
McCarthy 2026. Justin McCarthy, Software Factories And The Agentic Moment, 6 February 2026. Scenarios stored outside the codebase as holdouts.
McCarthy techniques. Techniques, from the same source. Code judged only by its observable behaviour.
MCP specification. Model Context Protocol specification. An open standard for connecting AI applications to tools and data. Not opened this week.
RFC 2104. H. Krawczyk, M. Bellare and R. Canetti, HMAC: Keyed-Hashing for Message Authentication, February 1997. Not opened this week.
Schluntz and Zhang 2024. Erik Schluntz and Barry Zhang, Building effective agents, 19 December 2024. When to use fixed workflows and when to use agents.
Shapiro 2026. Dan Shapiro, The Five Levels: from Spicy Autocomplete to the Dark Factory, 23 January 2026.
τ-bench 2024. Shunyu Yao and others, τ-bench: A Benchmark for Tool-Agent-User Interaction in Real-World Domains, 2024. Goal states and pass^k; the abstract reports agents succeeding on under half of tasks and pass^8 under 25% in the retail domain.
