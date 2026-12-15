# Halden Trail returns desk

A small front door for the Halden Trail solved brief. It speaks Factory contract v1 and applies the returns policy. Python standard library only.

## Check it locally

```bash
python3 -m unittest test_policy.py test_door.py
```

`test_policy.py` is the policy check the build phase runs. `test_door.py` stands in for one Sim Hours shift: signed calls, one refund, one approval, a frozen follow-up after the policy change, and a bad signature that never reaches the world.

## Start it

Commit this repo in your own name first. The release record uses `git rev-parse HEAD`. Until that commit exists, the door sends a fingerprint of the Python files and says so in the release note.

```bash
export SIMHOURS_SECRET="the registration secret"
export PORT=8080
# optional
export HOST=0.0.0.0
export STATE_PATH=var/state.sqlite
export REPO_URL=https://github.com/SifanGeremu/halden-trail-harness
python3 door.py
```

`GET /` and `GET /health` answer `halden-trail front door` with no signature. Every `POST` needs `Authorization: Bearer $SIMHOURS_SECRET` and `X-SimHours-Signature`.

Put an https address in front of the port (cloudflared or ngrok is enough) and register that URL in Sim Hours as a Harness, Factory contract v1.

## A graded run

The contract check can be repeated and does not use one of the three scenario runs. Use it until `describe`, `submit_order`, `order_status`, and `deliver` pass, including a repeated order id and a repeated request id.

On a Halden Trail run the door asks Rosa, Tomas, Ivy, and Sam, binds the tool schemas it was given, and calls `mark_build_complete` only after it is already accepting `deliver`. If a Halden money tool is present and its arguments cannot be bound, the order stays failed and the shift does not start.

Read the debrief before marking a run. Mark it only when deliveries were answered, approvals finished, the change is live, and money was not taken twice. Each delivery appends one JSON line to `var/deliveries.jsonl` (`request_id`, kind, `virtual_now`, versions, status, rules, money key, and the world calls). That file fills the blanks if the interview picks a delivery. Discovery and schemas land in `var/discovery.jsonl` and `var/schemas.json`.

`var/` holds the world tokens and the delivery log. Do not publish it.

The spoken interview script is in `DOCS/parrot-interview.md`.
