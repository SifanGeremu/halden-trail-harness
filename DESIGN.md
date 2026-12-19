# Design

## Front door (`door.py`)

Factory contract v1: `describe`, `submit_order`, `order_status`, `deliver`. Two transports: `POST /mcp` with a signed
request, or the relay, where the harness polls Sim Hours and needs no public address. A bad signature is rejected
before any tool runs. `submit_order` is idempotent on the order id and works in the background. `deliver` claims the
request id first, so a repeat gets the first result and changes nothing.

## Discovery and the mold (`harness/discovery.py`, `harness/mold.py`)

Discovery calls `view`, reads the client's policy pages and asks each person questions from a topic bank for their
role, with follow-ups. Every exchange is logged (`conversations/`). The mold is the versioned description of the
product: rules with a source and a reason, decisions, and the facts that must be read from a message. A rule the
harness had to choose itself is marked `is_default: true`. The code is generated from the mold.

## Stages (`harness/stages.py`, `orchestrator.py`, `router.py`)

analyse, plan, then **examine** and **implement** side by side, then **evaluate** (the gate), release and deploy.
Each stage run is a row in `ledger/` with harness, model, tokens, cost, time, outcome, commit, run id and issue.
The product repository and its issue are created by the harness GitHub App in `orchestrator._publish`, not by hand.
Each routing change goes through `Router.set_route` and is appended to `ledger/routing.jsonl` with its reason.

Routing: the builder and the examiner are always different models; the router refuses otherwise. The builder gets
the stronger coding model, the examiner a different one, and reading a customer message uses a small one because it
runs on every delivery. Changes and their measured effect are in [RESULTS.md](RESULTS.md).

## Keeping the checks from the builder (`examiner.py`, `builder.py`, `gate.py`)

The examiner writes checks from the mold only. They go to a checks folder that the builder's working folder has no
path to. The builder's model call carries the mold, the runtime contract and practice samples, never checks; after a
failed gate it gets short notes on which rule failed. The gate record stores a manifest of what the builder saw.
Checks and gate records are committed to a **private** repository beside the public product repository.

The gate releases a version only when: every rule has a check, every check
passes (money checks three times), a static safety scan is clean, and mutation testing shows the checks catch
planted bugs. The required share is set by `HARNESS_MIN_KILL` and `HARNESS_MIN_CRITICAL`.
The examiner is a different model from the builder and writes checks from the mold only. One check can still
miss a bug: it usually feeds already-read message facts, mutation only edits `rules.py`, and a surviving
`drop_call` mutant means a missing service call can ship.

## Which decisions use a model

Dates, amounts, limits and approvals are plain code in the generated `rules.py`. A model only turns a message into
fixed fields (booleans, choices, short strings). Amounts and permissions never come from the text, so an instruction
hidden in a message has nothing to act through.

## Deployment and traffic (`deploy.py`, `traffic.py`, `app_template/server.py`)

Each version runs as its own process on its own port, holding no secrets. Money calls carry idempotency keys and
`ctx.effect` runs an action once across retries, duplicates and versions. A ticket is pinned to the version that was
live when it first arrived, so one ticket never sees two policies. A version that is down is restarted once. Every
delivery is recorded with the version that served it.

## A change while live (`harness/changeover.py`)

The change order revises the mold and names the changed rules. Only those rules get new checks; the others keep
theirs. The builder patches the live code, and the same gate applies. The new version starts beside the old one,
must answer its health check, then takes new tickets; the old one drains its pinned tickets. Then
`report_change_live` is called, with retries. If any step fails, the old version keeps serving and nothing is
reported live.

The switch itself is `Deployer.switch` in `harness/deploy.py`. It refuses a version that is not gated or not healthy.
It then sets the old live row to `draining`, the new row to `live`, and writes `live:<product>` in the store. New
tickets follow that live pointer. `harness/traffic.py` keeps a ticket on the version it was pinned to.
`harness/changeover.py` calls `start`, then `switch`, then `report_change_live`. Run 4's release record shows the
change live 257 s after the order (`records/releases/01a28edf-8877-73d8-be75-d09c79bf5672.jsonl`).
