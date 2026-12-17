"""Model access. One interface, three real backends and a fake for tests.

  gateway : the run's model_gateway (used when submit_order provides one)
  api     : ANTHROPIC_API_KEY from the environment / .env
  cli     : the local Claude Code binary (`claude -p`), run in an empty workdir

Cost is an estimate from the token counts and PRICES unless the gateway meters it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

import requests

# USD per million tokens (input, output). Estimates, labelled as such in every report.
PRICES = {"claude-opus-5-5": (15.0, 75.0), "claude-sonnet-5-5": (3.0, 15.0), "claude-haiku-5-5": (1.0, 5.0)}


@dataclass
class Reply:
    text: str
    model: str
    tokens: int = 0
    cost: float = 0.0
    metered: bool = False


def estimate_cost(model: str, tin: int, tout: int) -> float:
    pin, pout = PRICES.get(model, (3.0, 15.0))
    return round((tin * pin + tout * pout) / 1e6, 6)


class LLM:
    name = "base"

    def complete(self, system: str, prompt: str, model: str) -> Reply:  # pragma: no cover
        raise NotImplementedError


class FakeLLM(LLM):
    """fn(system, prompt, model) -> text. Used by tests and offline rehearsals."""
    name = "fake"

    def __init__(self, fn):
        self.fn, self.calls = fn, []

    def complete(self, system, prompt, model):
        self.calls.append((system, prompt, model))
        text = self.fn(system, prompt, model)
        return Reply(text, model, tokens=len(prompt) // 4 + len(text) // 4)


class HTTPLLM(LLM):
    """Anthropic Messages API, directly or through a gateway that speaks the same shape."""
    name = "api"

    def __init__(self, key: str, base_url: str = "https://api.anthropic.com", metered: bool = False, timeout: int = 300):
        self.key, self.base, self.metered, self.timeout = key, base_url.rstrip("/"), metered, timeout

    def complete(self, system, prompt, model):
        r = requests.post(
            f"{self.base}/v1/messages", timeout=self.timeout,
            headers={"x-api-key": self.key, "authorization": f"Bearer {self.key}",
                     "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": model, "max_tokens": 16000, "system": system,
                  "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        body = r.json()
        text = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")
        u = body.get("usage") or {}
        tin, tout = int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))
        return Reply(text, model, tin + tout, estimate_cost(model, tin, tout), self.metered)


class CLILLM(LLM):
    """Claude Code in print mode, in a fresh empty directory with a scrubbed environment."""
    name = "cli"

    def __init__(self, exe: str, timeout: int = 600):
        self.exe, self.timeout = exe, timeout

    def complete(self, system, prompt, model):
        with tempfile.TemporaryDirectory() as wd:
            env = {k: v for k, v in os.environ.items()
                   if k in ("PATH", "HOME", "LANG", "TERM") or k.startswith(("CLAUDE", "ANTHROPIC_"))}
            p = subprocess.run(
                [self.exe, "-p", prompt, "--model", model, "--append-system-prompt", system,
                 "--output-format", "json", "--tools", ""],
                cwd=wd, env=env, capture_output=True, text=True, timeout=self.timeout)
        if p.returncode != 0:
            raise RuntimeError(f"cli failed: {p.stderr[-300:]}")
        body = json.loads(p.stdout)
        u = body.get("usage") or {}
        tin = int(u.get("input_tokens", 0)) + int(u.get("cache_read_input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0))
        tout = int(u.get("output_tokens", 0))
        cost = float(body.get("total_cost_usd") or estimate_cost(model, tin, tout))
        return Reply(str(body.get("result") or ""), model, tin + tout, cost, False)


def from_env(gateway: dict | None = None) -> LLM:
    """Prefer the run's gateway, then an API key, then the local CLI."""
    if gateway:
        base = next((gateway[k] for k in ("base_url", "url", "address", "endpoint", "anthropic_base_url") if gateway.get(k)), None)
        key = next((gateway[k] for k in ("key", "api_key", "token") if gateway.get(k)), None)
        if base and key:
            return HTTPLLM(key, base, metered=True)
    if os.environ.get("ANTHROPIC_API_KEY"):
        return HTTPLLM(os.environ["ANTHROPIC_API_KEY"])
    exe = os.environ.get("CLAUDE_CODE_EXECPATH") or shutil.which("claude")
    if exe:
        return CLILLM(exe)
    raise RuntimeError("no model available: no gateway, no ANTHROPIC_API_KEY, no claude binary")
