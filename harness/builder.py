"""Builder: turns a mold into rules.py. It sees the mold, the runtime contract and practice
samples. It never sees checks: the model call carries only that text, and the workdir it writes
into contains only the files listed in the manifest."""
from __future__ import annotations

import ast
import hashlib
import json
import re
import shutil
import time
from pathlib import Path

from harness.contract import RUNTIME_CONTRACT
from harness.mold import Mold

SYSTEM = "You are a careful engineer writing deterministic business rules code. Output one python file in a ```python block."
ALLOWED = {"json", "re", "math", "decimal", "datetime", "fractions", "typing", "dataclasses",
           "collections", "itertools", "functools", "enum", "zoneinfo", "__future__"}
DANGEROUS_ATTRS = {"__class__", "__globals__", "__subclasses__", "__bases__", "__mro__", "__dict__", "__builtins__",
                   "__code__", "__import__", "__getattribute__", "__loader__", "__closure__", "__func__", "__self__"}
BANNED_CALLS = {"eval", "exec", "open", "compile", "__import__", "input", "globals", "locals",
                "getattr", "setattr", "delattr", "vars", "dir", "breakpoint"}
# the documented ctx surface; anything else on a `ctx` name is refused (and the live facade has nothing else)
CTX_SURFACE = {"call", "effect", "event_seen", "event_done", "link_approval", "get", "put", "read_message"}
# ways from an allowed module to the machine
ESCAPES = {"sys", "os", "builtins", "modules", "codecs", "environ", "importlib", "subprocess"}


def scan(src: str) -> list[str]:
    """Static safety scan. Also stops a build from depending on harness or legacy code."""
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return [f"syntax error line {exc.lineno}"]
    bad = []
    has_handle = False
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            bad += [f"import {a.name}" for a in n.names if a.name.split(".")[0] not in ALLOWED]
        elif isinstance(n, ast.ImportFrom):
            if (n.module or "").split(".")[0] not in ALLOWED or n.level:
                bad.append(f"import from {n.module}")
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in BANNED_CALLS:
            bad.append(f"call {n.func.id}")
        elif isinstance(n, ast.Attribute) and (n.attr in DANGEROUS_ATTRS or n.attr in ESCAPES
                                               or (n.attr.startswith("__") and n.attr != "__init__")):
            bad.append(f"dunder access {n.attr}")
        elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "ctx" and n.attr not in CTX_SURFACE:
            bad.append(f"ctx.{n.attr} is not part of the contract")
        elif isinstance(n, ast.FunctionDef) and n.name == "handle" and len(n.args.args) == 2:
            has_handle = True
    if not has_handle:
        bad.append("no handle(ctx, req)")
    return bad


def extract(text: str) -> str:
    m = re.findall(r"```(?:python)?\s*\n(.*?)```", text, re.S)
    return (max(m, key=len) if m else text).strip() + "\n"


class Builder:
    def __init__(self, llm, model: str, workroot: str | Path = "workdirs"):
        self.llm, self.model, self.workroot = llm, model, Path(workroot)

    def prompt(self, mold: Mold, samples: dict | None, feedback: list[dict] | None, previous: str | None = None) -> str:
        parts = [RUNTIME_CONTRACT, "\nThe mold (the client's rules; defaults were chosen by us because nobody answered):\n"]
        parts += [f"- {r.id}{' [DEFAULT]' if r.is_default else ''}: {r.text}" for r in mold.rules]
        if mold.facts:
            parts.append("\nFACTS for ctx.read_message (use these names): " + json.dumps(mold.facts))
        if mold.metrics:
            parts.append("\nSuccess measures: " + "; ".join(mold.metrics))
        if samples:
            parts.append("\nREAL practice-service data. Read responses using EXACTLY these field names and units; "
                         "call tools with exactly these parameters:\n"
                         + json.dumps({k: v for k, v in samples.items() if not k.startswith("_")}))
        if previous:
            parts.append("\nThe current rules.py. Change only what is needed and return the COMPLETE file:\n"
                         "```python\n" + previous + "\n```")
        if feedback:
            parts.append("\nYour previous attempt failed the gate on these rules (details withheld):\n"
                         + "\n".join(f"- {f['rule']}: {f['note']}" for f in feedback))
        parts.append("\nWrite rules.py now.")
        return "\n".join(parts)

    def build(self, mold: Mold, *, samples: dict | None = None, feedback: list[dict] | None = None,
              previous: str | None = None) -> dict:
        t0 = time.time()
        wd = self.workroot / mold.product / f"v{mold.version}"
        if wd.exists():
            shutil.rmtree(wd)  # every attempt starts from an empty directory
        wd.mkdir(parents=True)
        (wd / "mold.yaml").write_text(mold.to_yaml())
        rep = self.llm.complete(SYSTEM, self.prompt(mold, samples, feedback, previous), self.model)
        src = extract(rep.text)
        problems = scan(src)
        (wd / "rules.py").write_text(src)
        files = sorted(p.name for p in wd.iterdir())
        manifest = {"files": files, "sha": {f: hashlib.sha256((wd / f).read_bytes()).hexdigest()[:12] for f in files},
                    "checks_visible": False, "prompt_has_checks": False, "model": self.model,
                    "backend": getattr(self.llm, "name", "?")}
        (wd / "MANIFEST.json").write_text(json.dumps(manifest, indent=1))
        return {"rules_path": str(wd / "rules.py"), "problems": problems, "manifest": manifest,
                "tokens": rep.tokens, "cost": rep.cost, "secs": time.time() - t0}
