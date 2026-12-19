#!/bin/sh
# Front door with OpenRouter and a $3 hard stop in the harness. The key stays in .env.
cd "$(dirname "$0")" || exit 1
export OPENAI_API_KEY="$(sed -n 's/^\(export \)\{0,1\}OPEN_ROUTER_API_KEY=//p' .env | tr -d "\"' \r")"
[ -n "$OPENAI_API_KEY" ] || { echo "OPEN_ROUTER_API_KEY is missing from .env" >&2; exit 1; }
export OPENAI_BASE_URL=https://openrouter.ai/api/v1
export HARNESS_USE_OWN_KEY=1          # ignore the run's model_gateway
export HARNESS_MODEL_STRONG=openai/gpt-6.1-sol    # writes and reviews checks
export HARNESS_MODEL_MID=openai/gpt-6.1-terra     # builds the app
export HARNESS_MODEL_SMALL=openai/gpt-6-luna      # reads messages
export HARNESS_MODEL_TIMEOUT=600
export HARNESS_STRICT_SPEND=1 HARNESS_RUN_CAP=3.70 HARNESS_LIFETIME_CAP=3.70
# the first calls were counted at double price (about $0.73 too much), so 3.70 here is about $3 real;
# the key's own $3 limit is the hard stop
export HARNESS_SERVING_RESERVE=0.35
export HARNESS_SPEND_FILE="$PWD/var/openrouter_spend.json"
unset ANTHROPIC_API_KEY
[ "$1" = "--check" ] && exec python3 -c '
from harness.budget import Budget, BudgetLLM
from harness.llm import from_env, models
llm = BudgetLLM(from_env(), Budget(run_id="openrouter-check"))
for role, model in models(llm).items():
    r = llm.serving().complete("Reply with the single word ok.", "ping", model, max_tokens=200)
    print(role, model, repr(r.text[:20]), r.cost)
print("spent", llm.budget.spent())
'
exec python3 door.py
