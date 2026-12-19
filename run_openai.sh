#!/bin/sh
# Front door with your own OpenAI key and about a $4 stop in the harness. The key stays in .env.
# The harness counts direct OpenAI calls at twice the listed price, so its cap of 8.00 is about $4 real.
# This is not a limit on OpenAI's side.
cd "$(dirname "$0")" || exit 1
export OPENAI_API_KEY="$(sed -n 's/^\(export \)\{0,1\}OPENAI_API_KEY=//p' .env | tr -d "\"' \r")"
[ -n "$OPENAI_API_KEY" ] || { echo "OPENAI_API_KEY is missing from .env" >&2; exit 1; }
unset OPENAI_BASE_URL ANTHROPIC_API_KEY
export HARNESS_USE_OWN_KEY=1          # ignore the run's model_gateway
export HARNESS_MODEL_STRONG=gpt-6.1-terra  # writes and reviews checks
export HARNESS_MODEL_MID=gpt-6.1-sol       # reads the interviews and builds the app
export HARNESS_MODEL_SMALL=gpt-6-luna      # reads messages
export HARNESS_MODEL_TIMEOUT=600
export HARNESS_STRICT_SPEND=1 HARNESS_RUN_CAP=8.00 HARNESS_LIFETIME_CAP=8.00
export HARNESS_SERVING_RESERVE=0.70   # kept for reading messages in the shift (about $0.35 real)
export HARNESS_SPEND_FILE="$PWD/var/openai_run_spend.json"   # separate from the rehearsal and OpenRouter records
[ "$1" = "--check" ] && exec python3 -c '
from harness.budget import Budget, BudgetLLM
from harness.llm import from_env, models
llm = BudgetLLM(from_env(), Budget(run_id="openai-check"))
for role, model in models(llm).items():
    r = llm.serving().complete("Reply with the single word ok.", "ping", model, max_tokens=200)
    print(role, model, repr(r.text[:20]), r.cost)
print("counted", llm.budget.spent(), "of", llm.budget.lifetime_cap)
'
exec python3 door.py
