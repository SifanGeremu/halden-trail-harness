#!/bin/sh
# Front door for factory-contract-check only: stub mode, no model, no spend, no GitHub publishing.
# Never use it for a graded run.
cd "$(dirname "$0")" || exit 1
export HARNESS_STUB=1 STATE_PATH=var/simhours/state.sqlite
export OPENAI_API_KEY= ANTHROPIC_API_KEY= GITHUB_APP_ID=
mkdir -p var/simhours
exec python3 door.py
