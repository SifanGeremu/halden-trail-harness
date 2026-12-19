#!/bin/sh
# Front door with NVIDIA's OpenAI-compatible service. The key stays in .env.
cd "$(dirname "$0")" || exit 1
export OPENAI_API_KEY="$(sed -n 's/^\(export \)\{0,1\}NVIDIA_API_KEY=//p' .env | tr -d "\"' \r")"
export OPENAI_BASE_URL=https://integrate.api.nvidia.com/v1
export HARNESS_USE_OWN_KEY=1          # the model names below only exist on this service
export HARNESS_MODEL_STRONG=moonshotai/kimi-k3.1-pro            # writes the checks
export HARNESS_MODEL_MID=nvidia/nemotron-3-ultra-550b-a55b      # builds the app
export HARNESS_MODEL_SMALL=nvidia/nemotron-3.5-lightning-30b-a3b  # reads messages
export HARNESS_MODEL_TIMEOUT=600
# spend figures for unlisted models are guesses on the high side, so the caps are raised to match
export HARNESS_RUN_CAP=100 HARNESS_LIFETIME_CAP=300
unset ANTHROPIC_API_KEY
exec python3 door.py
