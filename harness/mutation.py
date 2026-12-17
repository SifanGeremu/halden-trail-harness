"""Plant bugs in rules.py and see whether the checks notice. A check set that catches none is worthless."""
from __future__ import annotations

import ast
import random
from dataclasses import dataclass

CMP = {ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq}
ARITH = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult, ast.Div: ast.Mult}
STATUS = {"handled": "deferred", "deferred": "handled", "rejected": "handled"}


@dataclass
class Mutant:
    id: str
    kind: str
    line: int
    desc: str
    source: str


def _sites(tree):
    """(kind, node, apply(node)) for every place a bug can be planted."""
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in CMP:
            out.append(("compare", n))
        elif isinstance(n, ast.Constant) and type(n.value) in (int, float) and not isinstance(n.value, bool):
            out.append(("constant", n))
        elif isinstance(n, ast.BinOp) and type(n.op) in ARITH:
            out.append(("arith", n))
        elif isinstance(n, ast.BoolOp):
            out.append(("boolop", n))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in STATUS:
            out.append(("status", n))
        elif isinstance(n, ast.If):
            out.append(("negate", n))
        elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and "ctx" in ast.dump(n.value.func):
            out.append(("drop_call", n))
    return out


def _mutate(src: str, idx: int):
    tree = ast.parse(src)
    kind, node = _sites(tree)[idx]
    if kind == "compare":
        node.ops = [CMP[type(node.ops[0])]()]
        d = "comparison flipped at boundary"
    elif kind == "constant":
        node.value = node.value + 1
        d = f"constant {node.value - 1} -> {node.value}"
    elif kind == "arith":
        node.op = ARITH[type(node.op)]()
        d = "arithmetic operator swapped"
    elif kind == "boolop":
        node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
        d = "and/or swapped"
    elif kind == "status":
        d = f"status {node.value!r} -> {STATUS[node.value]!r}"
        node.value = STATUS[node.value]
    elif kind == "negate":
        node.test = ast.UnaryOp(op=ast.Not(), operand=node.test)
        d = "condition negated"
    else:
        node.value = ast.Constant(value=None)
        d = "service/effect call removed"
    ast.fix_missing_locations(tree)
    return kind, getattr(node, "lineno", 0), d, ast.unparse(tree)


def mutants(src: str, limit: int = 60, seed: int = 7) -> list[Mutant]:
    n = len(_sites(ast.parse(src)))
    idx = list(range(n))
    random.Random(seed).shuffle(idx)
    out = []
    for i in sorted(idx[:limit]):
        try:
            kind, line, d, new = _mutate(src, i)
        except Exception:
            continue
        if new.strip() != ast.unparse(ast.parse(src)).strip():
            out.append(Mutant(f"m{i}", kind, line, d, new))
    return out
