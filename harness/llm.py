"""Model access. One interface, three real backends and a fake for tests.

  gateway : the run's model_gateway (used when submit_order provides one)
  api     : ANTHROPIC_API_KEY or OPENAI_API_KEY from the environment / .env
  cli     : the local Claude Code binary, ONLY with HARNESS_ALLOW_CLI=1 (it uses your login)

Cost is an estimate from the token counts and PRICES unless the gateway meters it.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

import requests

log = logging.getLogger("llm")

# USD per million tokens (input, output). Estimates, labelled as such in every report.
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
          # twice the listed price, as a margin for the spending cap
          "gpt-6.1-terra": (2.0, 10.0), "gpt-6-luna": (0.20, 1.0), "gpt-6.1-sol": (4.0, 20.0),
          "openai/gpt-6.1-terra": (1.1, 5.5), "openai/gpt-6-luna": (0.11, 0.55), "openai/gpt-6.1-sol": (2.2, 11.0)}  # OpenRouter list + 10%
UNKNOWN_PRICE = (5.0, 25.0)  # a model we have no price for is assumed expensive, so caps stay safe
# These models think by default, and thinking is billed as output and counts against max_tokens,
# so the effort is always stated.
EFFORT = {"claude-opus-5-5": "medium", "claude-sonnet-5-5": "medium", "claude-haiku-5-5": "low"}


class Truncated(RuntimeError):
    """Cut off at the token limit, or declined: it is paid for, and it is not usable."""

    def __init__(self, message: str, cost: float = 0.0):
        super().__init__(message)
        self.cost = cost


@dataclass
class Reply:
    text: str
    model: str
    tokens: int = 0
    cost: float = 0.0
    metered: bool = False


def estimate_cost(model: str, tin: int, tout: int) -> float:
    pin, pout = PRICES.get(model, UNKNOWN_PRICE)
    return round((tin * pin + tout * pout) / 1e6, 6)


class LLM:
    name = "base"

    def complete(self, system: str, prompt: str, model: str, max_tokens: int = 16000) -> Reply:  # pragma: no cover
        raise NotImplementedError


class FakeLLM(LLM):
    """fn(system, prompt, model) -> text. Used by tests and offline rehearsals."""
    name = "fake"

    def __init__(self, fn):
        self.fn, self.calls = fn, []

    def complete(self, system, prompt, model, max_tokens: int = 12000):
        self.calls.append((system, prompt, model))
        text = self.fn(system, prompt, model)
        return Reply(text, model, tokens=len(prompt) // 4 + len(text) // 4)


class HTTPLLM(LLM):
    """Anthropic Messages API, directly or through a gateway that speaks the same shape."""
    name = "api"

    def __init__(self, key: str, base_url: str = "https://api.anthropic.com", metered: bool = False, timeout: int = 600):
        self.key, self.base, self.metered, self.timeout = key, base_url.rstrip("/"), metered, timeout

    def _post(self, path, headers, body):
        base = self.base[:-3] if self.base.endswith("/v1") else self.base
        r = requests.post(base + path, timeout=self.timeout, headers=headers, json=body)
        r.raise_for_status()
        return r.json()

    def _reply(self, text, model, tin, tout, truncated):
        cost = estimate_cost(model, tin, tout)
        if truncated:
            raise Truncated(f"{model} reply was cut off at the token limit", cost)
        return Reply(text, model, tin + tout, cost, self.metered)

    def complete(self, system, prompt, model, max_tokens: int = 12000):
        headers = {"x-api-key": self.key, "authorization": f"Bearer {self.key}",
                   "anthropic-version": "2023-06-01", "content-type": "application/json"}
        request = {"model": model, "max_tokens": max_tokens, "system": system,
                   "messages": [{"role": "user", "content": prompt}]}
        if model in EFFORT:
            request["output_config"] = {"effort": EFFORT[model]}
        if self.base == "https://api.anthropic.com" and model in ("claude-opus-5-5", "claude-sonnet-5-5"):
            headers["anthropic-beta"] = "server-side-fallback-2026-07-01"  # a declined request is re-run, not lost
            request["fallbacks"] = "default"
        body = self._post("/v1/messages", headers, request)
        if body.get("stop_reason") == "refusal":
            u = body.get("usage") or {}
            raise Truncated(f"{model} declined the request",
                            estimate_cost(model, int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))))
        model = body.get("model") or model  # a fallback is priced as what actually ran
        text = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")
        u = body.get("usage") or {}
        return self._reply(text, model, int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0)),
                           body.get("stop_reason") == "max_tokens")


class OpenAILLM(HTTPLLM):
    """OpenAI-style chat completions. Model names come from HARNESS_MODEL_STRONG / _MID / _SMALL."""

    def __init__(self, key: str, base_url: str = "https://api.openai.com", metered: bool = False, timeout: int = 300):
        super().__init__(key, base_url, metered, timeout)

    def complete(self, system, prompt, model, max_tokens: int = 12000):
        body = self._post("/v1/chat/completions",
                          {"authorization": f"Bearer {self.key}", "content-type": "application/json"},
                          {"model": model, "max_completion_tokens": max_tokens,
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
        choice = (body.get("choices") or [{}])[0]
        u = body.get("usage") or {}
        return self._reply((choice.get("message") or {}).get("content") or "", model,
                           int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0)),
                           choice.get("finish_reason") == "length")


class CLILLM(LLM):
    """Claude Code in print mode, in a fresh empty directory with a scrubbed environment."""
    name = "cli"

    def __init__(self, exe: str, timeout: int = 600):
        self.exe, self.timeout = exe, timeout

    def complete(self, system, prompt, model, max_tokens: int = 12000):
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


def models(llm: "LLM | None" = None) -> dict:
    """strong (examiner), mid (builder, discovery, change), small (message reader)."""
    openai = isinstance(getattr(llm, "inner", llm), OpenAILLM)
    out = {k: os.environ.get(f"HARNESS_MODEL_{k.upper()}") or ("" if openai else v)
           for k, v in (("strong", "claude-opus-5-5"), ("mid", "claude-sonnet-5-5"), ("small", "claude-haiku-5-5"))}
    if not all(out.values()) or out["strong"] == out["mid"]:
        raise RuntimeError("set HARNESS_MODEL_STRONG, HARNESS_MODEL_MID and HARNESS_MODEL_SMALL "
                           "(strong and mid must differ)")
    return out


def gateway_backend(gateway: dict) -> "LLM | None":
    """Each address goes with the API shape it names. With both, Anthropic wins: the default models are Claude."""
    pick = lambda *names: next((gateway[k] for k in names if gateway.get(k)), None)
    key = pick("key", "api_key", "token")
    if not key:
        return None
    anthropic, openai = pick("anthropic_base_url", "anthropic_url"), pick("openai_base_url", "openai_url")
    if anthropic:
        return HTTPLLM(key, anthropic, metered=True)
    if openai:
        return OpenAILLM(key, openai, metered=True)
    base = pick("base_url", "url", "address", "endpoint")
    if not base:
        return None
    shape = " ".join(str(gateway.get(k) or "") for k in ("type", "provider", "format", "api")).lower()
    return (OpenAILLM if "openai" in shape else HTTPLLM)(key, base, metered=True)


def from_env(gateway: dict | None = None) -> LLM:
    """The order's gateway first, then your API key. The Claude login is never used unasked."""
    if gateway and os.environ.get("HARNESS_USE_OWN_KEY") != "1":
        found = gateway_backend(gateway)
        if found:
            return found
        log.warning("model_gateway not understood (fields: %s); trying your own keys", ", ".join(sorted(map(str, gateway))))
    if os.environ.get("ANTHROPIC_API_KEY"):
        return HTTPLLM(os.environ["ANTHROPIC_API_KEY"])
    if os.environ.get("OPENAI_API_KEY"):
        return OpenAILLM(os.environ["OPENAI_API_KEY"], os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com",
                         timeout=int(os.environ.get("HARNESS_MODEL_TIMEOUT", "300")))
    if os.environ.get("HARNESS_ALLOW_CLI") == "1":
        exe = os.environ.get("CLAUDE_CODE_EXECPATH") or shutil.which("claude")
        if exe:
            return CLILLM(exe)
    raise RuntimeError("no model available: no gateway, ANTHROPIC_API_KEY or OPENAI_API_KEY "
                       "(HARNESS_ALLOW_CLI=1 uses your Claude login)")
