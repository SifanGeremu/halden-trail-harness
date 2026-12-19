"""Discovery: read the world, ask its people, log every exchange.

`world` is anything with .call(tool, args) (world.World or a test fake).
`model` is an optional callable(prompt, system)->str used once, to plan the questions.
Follow-ups always come from fixed templates.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

MAX_Q = 500
# Topic bank by role. Domain-neutral: it asks how the client's business decides,
# not about any one product.
TOPICS = {
    "success": [
        "What does success look like for this work, as a number, and what must never happen?",
        "Which requests must always go to a person rather than be decided automatically?",
        "What counts as routine, and what counts as odd?",
    ],
    "finance": [
        "Is there an approval limit for refunds, and who approves?",
        "What is the approval limit, who approves, and does exactly the limit need approval?",
        "Which fees or deductions apply, when, and how many times?",
        "Is there a cap on what can be paid out, and what counts against it?",
        "How are repeat requests from the same customer treated?",
        "Where does the money go: original payment method, credit, or something else?",
    ],
    "rules": [
        "Please state every rule you own, one at a time, with its number or name.",
        "What are the time limits, and does the day of delivery count as day 0 or day 1?",
        "Which items or cases are exceptions to those rules?",
        "What happens when something is defective, incomplete, a gift or part of a kit?",
        "What must we know before acting, and what do we do when it is missing?",
        "How should replies be worded, how long, and how signed?",
    ],
    "systems": [
        "How do retries and idempotency keys work, and which errors are safe to retry?",
        "Where do approval decisions arrive, can they arrive twice, and in what order?",
        "Which channel or queue gets approval requests, and what is it called exactly?",
        "Are there scheduled jobs or reports we must produce besides tickets?",
    ],
}
ROLE_WORDS = {
    "success": ("success", "operations", "head of", "manager", "director", "owner", "goal"),
    "finance": ("finance", "accounts", "approv", "limit", "fee", "accounting", "payment"),
    "rules": ("support", "lead", "returns", "rule", "policy", "agent", "service"),
    "systems": ("it", "systems", "engineer", "tech", "retry", "error", "devops"),
}
# every person is asked these, whatever their title
CORE = [
    "Which decisions in this work are yours? State each rule with its exact limits, numbers and exceptions.",
    "Are there reports we must file on a schedule, and when?",
    "What would a newcomer get wrong here?",
    "What work is not a customer message: scheduled jobs, reports, approvals, events from other systems?",
    "What must always go to a person, and what must never happen?",
    "What should happen when a customer asks to change, pause or cancel something, and by when?",
]
PLAN_SYSTEM = ("You plan interview questions for building an automation for a client you have never seen. "
               "Ask only about this client's work, in this client's words. Keep each question short and about ONE subject, "
               "such as 'Is there an approval limit, and who approves?' or 'Do some kinds of customer have special rules?'. "
               "A question that packs several subjects together gets a vague answer.")
HEDGE = re.compile(r"\b(it depends|depends|usually|normally|generally|sometimes|unless|except|"
                   r"typically|mostly|in most cases|case by case|not always)\b", re.I)
NUMBER = re.compile(r"\d")


def _walk(x):
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from _walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from _walk(v)


def _s(d, *keys):
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def parse_view(view) -> dict:
    """Tolerant read of `view`: personas (id, name, role, topics) and global suggested questions."""
    people, seen = [], set()
    listed = [d["personas"] for d in _walk(view) if isinstance(d.get("personas"), list) and d["personas"]]
    for d in _walk(listed or view):
        pid = _s(d, "persona_id", "person_id", "id", "handle")
        if not pid or pid in seen or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,99}", pid):
            continue
        name = _s(d, "name", "display_name", "persona")
        role = _s(d, "role", "title", "job")
        about = d.get("ask_about") or d.get("topics") or d.get("about") or ""
        if isinstance(about, list):
            about = "; ".join(str(a) for a in about)
        if not (name or role):
            continue
        seen.add(pid)
        sq = d.get("suggested_questions") or []
        people.append({"id": pid, "name": name, "role": role, "about": str(about),
                       "suggested": [q for q in sq if isinstance(q, str)]})
    top = []
    if isinstance(view, dict):
        top = [q for q in (view.get("suggested_questions") or []) if isinstance(q, str)]
    return {"personas": people, "suggested_questions": top}


def role_of(p: dict) -> str:
    text = f"{p['role']} {p['about']} {p['name']}".lower()
    # words are matched at a word start ("it" only as a whole word), so "kitchen" is not IT
    scores = {r: sum(bool(re.search(r"\b" + re.escape(w) + (r"\b" if w == "it" else ""), text)) for w in ws)
              for r, ws in ROLE_WORDS.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] else "rules"


class Discovery:
    def __init__(self, world, product: str, order_id: str, *, budget: int = 60,
                 reserve: int = 10, model=None, root: str | Path = "conversations",
                 retries: int = 3, sleep=time.sleep):
        self.world, self.product, self.order_id = world, product, order_id
        self.budget, self.reserve, self.model = budget, reserve, model
        self.retries, self.sleep = retries, sleep
        self.asked = 0
        self.path = Path(root) / product / f"{order_id}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _log(self, row: dict):
        row["ts"] = time.time()
        with self.path.open("a") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")

    def left(self) -> int:
        return self.budget - self.asked

    def ask(self, persona: str, question: str, *, topic: str = "", change: bool = False):
        """One question, with retry on timeout. The reserve is kept for the change order."""
        question = question.strip()[:MAX_Q]
        if self.left() <= (0 if change else self.reserve):
            self._log({"kind": "skipped", "persona": persona, "question": question,
                       "why": "budget"})
            return None
        self.asked += 1
        err = ""
        for attempt in range(self.retries):
            try:
                ans = self.world.call("ask_person", {"persona_id": persona, "question": question})
                text = _answer_text(ans)
                self._log({"kind": "qa", "persona": persona, "topic": topic,
                           "question": question, "answer": text, "attempt": attempt + 1,
                           "change": change})
                return text
            except Exception as exc:  # timeouts are retried; the question is not re-counted
                err = str(exc)[:200]
                self._log({"kind": "error", "persona": persona, "question": question,
                           "attempt": attempt + 1, "error": err})
                if not getattr(exc, "retryable", True):
                    break
                self.sleep(min(2 ** attempt, 4))
        return None

    def follow_up(self, persona: str, question: str, answer: str) -> str | None:
        """Follow up on hedges, bare numbers and exceptions in an answer."""
        if not answer:
            return None
        if HEDGE.search(answer):
            kind = "hedge"
        elif "except" in answer.lower():
            kind = "exception"
        else:
            return None
        m = HEDGE.search(answer)
        return (f"You said \"{m.group(0)}\". Please give the exact cases and numbers: "
                f"when does it apply, and when does it not?")[:MAX_Q]

    def read_policy(self) -> list[dict]:
        pages = []
        try:
            listed = self.world.call("policy_list", {})
        except Exception as exc:
            self._log({"kind": "error", "tool": "policy_list", "error": str(exc)[:200]})
            return pages
        ids = []
        for d in _walk(listed):
            pid = _s(d, "page_id", "id", "slug")
            if pid:
                ids.append(pid)
        for pid in dict.fromkeys(ids):
            try:
                body = _answer_text(self.world.call("policy_read", {"page_id": pid}))
            except Exception as exc:
                self._log({"kind": "error", "tool": "policy_read", "page": pid,
                           "error": str(exc)[:200]})
                continue
            pages.append({"page_id": pid, "text": body})
            self._log({"kind": "policy", "page_id": pid, "text": body})
        return pages

    def plan(self, parsed: dict, policy: list, request_text: str, tools: dict) -> dict:
        """One model call: questions for each person, from the request, people, policy and tool list."""
        if not self.model:
            return {}
        prompt = ("Client request:\n" + (request_text or "(none)")
                  + "\n\nPeople:\n" + json.dumps(parsed["personas"])
                  + "\n\nPolicy pages:\n" + json.dumps(policy)[:8000]
                  + "\n\nService tools:\n" + json.dumps(tools)[:6000]
                  + "\n\nWrite up to 8 specific questions per person, most important first, each under 300 "
                    "characters and naming its topic. Output ONLY JSON: {\"questions\": {\"<person id>\": [\"...\"]}}")
        try:
            found = re.search(r"\{.*\}", self.model(prompt, PLAN_SYSTEM), re.S)
            got = json.loads(found.group()).get("questions") or {}
            return {k: [q for q in v if isinstance(q, str)][:8] for k, v in got.items()}
        except Exception as exc:
            self._log({"kind": "error", "tool": "plan", "error": str(exc)[:200]})
            return {}

    def run(self, request_text: str = "", tools: dict | None = None) -> dict:
        """Full discovery. Returns {view, personas, qa, policy, request_text}; every exchange is logged."""
        view = self.world.call("view", {})
        parsed = parse_view(view)
        self._log({"kind": "view", "personas": [p["id"] for p in parsed["personas"]],
                   "suggested_questions": parsed["suggested_questions"]})
        policy = self.read_policy()
        planned = self.plan(parsed, policy, request_text, tools or {})
        queues = {}
        for p in parsed["personas"]:
            role = role_of(p)
            topic = list(dict.fromkeys(TOPICS[role][:1] + (planned.get(p["id"]) or TOPICS[role][1:])))
            qs = ([(q, "suggested") for q in p["suggested"]] + [(q, "core") for q in CORE[:2]]
                  + [(q, role) for q in topic[:2]] + [(q, "core") for q in CORE[2:]] + [(q, role) for q in topic[2:]])
            queues[p["id"]] = list({q: (q, t) for q, t in qs}.values())
        qa = []
        while any(queues.values()) and self.left() > self.reserve:
            for pid, queue in queues.items():  # one each per round, so the limit never starves the last person
                if not queue or self.left() <= self.reserve:
                    continue
                q, topic = queue.pop(0)
                ans = self.ask(pid, q, topic=topic)
                if ans is None:
                    continue
                qa.append({"persona": pid, "topic": topic, "question": q, "answer": ans})
                fq = self.follow_up(pid, q, ans)
                if fq:
                    fa = self.ask(pid, fq, topic="follow-up")
                    if fa is not None:
                        qa.append({"persona": pid, "topic": "follow-up", "question": fq, "answer": fa})
        return {"view": view, "personas": parsed["personas"], "qa": qa, "policy": policy,
                "request_text": request_text}


def _answer_text(x) -> str:
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        for k in ("answer", "text", "response", "message"):
            if isinstance(x.get(k), str):
                return x[k]
    return json.dumps(x, default=str)
