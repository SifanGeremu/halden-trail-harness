"""Deterministic Halden Trail returns decisions. No network."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

MONEY = Decimal("0.01")
LABEL_FEE = Decimal("8.00")
SIGN_OFF = "Halden Trail Support"
STOP = {"the", "and", "for", "with", "set", "item", "this", "that"}


def money(value: Decimal) -> Decimal:
    return value.quantize(MONEY, rounding=ROUND_HALF_UP)


def D(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or value is None:
        raise TypeError(value)
    if isinstance(value, int):
        return Decimal(value)
    return Decimal(str(value).strip())


def parse_when(value) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        text = str(value).strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            dt = datetime.strptime(text[:10], "%Y-%m-%d")
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def as_date(value) -> date:
    return parse_when(value).date()


def day_index(delivered, virtual_now) -> int:
    return max(0, (as_date(virtual_now) - as_date(delivered)).days)


def holiday_delivery(delivered) -> bool:
    d = as_date(delivered)
    return (d.month == 11 and d.day >= 15) or d.month == 12


def window_days(policy: "Policy", delivered) -> int:
    if policy.version >= 2 and holiday_delivery(delivered):
        return 45
    return 30


def within_year(delivered, virtual_now) -> bool:
    start = as_date(delivered)
    end = as_date(virtual_now)
    try:
        anniversary = start.replace(year=start.year + 1)
    except ValueError:
        anniversary = start.replace(year=start.year + 1, day=28)
    return end <= anniversary


@dataclass
class Policy:
    version: int
    approval_limit: Decimal
    late_bonus: Decimal


def policy_v1() -> Policy:
    return Policy(1, Decimal("250.00"), Decimal("0"))


def policy_v2() -> Policy:
    return Policy(2, Decimal("150.00"), Decimal("0.10"))


def select_policy(virtual_now, change_at) -> Policy:
    if change_at is not None and parse_when(virtual_now) > parse_when(change_at):
        return policy_v2()
    return policy_v1()


@dataclass
class KitPart:
    part_id: str
    name: str
    list_price: Decimal


@dataclass
class Line:
    line_id: str
    name: str
    price_paid: Decimal
    final_sale: bool = False
    already_refunded: Decimal = Decimal("0")
    parts: list[KitPart] = field(default_factory=list)
    list_price: Decimal | None = None


@dataclass
class Order:
    order_id: str
    email: str
    gift: bool
    delivered_on: date
    shipping_fee: Decimal
    open_dispute: bool
    lines: list[Line]
    customer_id: str | None = None


@dataclass
class Ticket:
    ticket_id: str
    text: str
    virtual_now: datetime
    order_id: str | None = None
    email: str | None = None
    customer_id: str | None = None


@dataclass
class PayLine:
    method: str
    line_id: str
    amount: Decimal
    key_suffix: str

    def to_dict(self) -> dict:
        return {
            "method": self.method,
            "line_id": self.line_id,
            "amount": format(self.amount, "f"),
            "key_suffix": self.key_suffix,
        }

    @staticmethod
    def from_dict(raw: dict) -> "PayLine":
        return PayLine(raw["method"], raw["line_id"], D(raw["amount"]), raw["key_suffix"])


@dataclass
class Decision:
    action: str
    amount: Decimal
    rules: list[str]
    needs_approval: bool
    status: str
    helpdesk_status: str | None
    reply: str
    note: str | None
    label: str
    summary: str
    defaults: list[str]
    policy_version: int
    line_ids: list[str] = field(default_factory=list)
    pay_lines: list[PayLine] = field(default_factory=list)
    order_id: str | None = None
    include_shipping: bool = False

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "amount": format(self.amount, "f"),
            "rules": self.rules,
            "needs_approval": self.needs_approval,
            "status": self.status,
            "helpdesk_status": self.helpdesk_status,
            "reply": self.reply,
            "note": self.note,
            "label": self.label,
            "summary": self.summary,
            "defaults": self.defaults,
            "policy_version": self.policy_version,
            "line_ids": self.line_ids,
            "pay_lines": [p.to_dict() for p in self.pay_lines],
            "order_id": self.order_id,
            "include_shipping": self.include_shipping,
        }

    @staticmethod
    def from_dict(raw: dict) -> "Decision":
        return Decision(
            action=raw["action"],
            amount=D(raw["amount"]),
            rules=list(raw["rules"]),
            needs_approval=bool(raw["needs_approval"]),
            status=raw["status"],
            helpdesk_status=raw.get("helpdesk_status"),
            reply=raw.get("reply") or "",
            note=raw.get("note"),
            label=raw.get("label") or "none",
            summary=raw.get("summary") or "",
            defaults=list(raw.get("defaults") or []),
            policy_version=int(raw["policy_version"]),
            line_ids=list(raw.get("line_ids") or []),
            pay_lines=[PayLine.from_dict(p) for p in raw.get("pay_lines") or []],
            order_id=raw.get("order_id"),
            include_shipping=bool(raw.get("include_shipping")),
        )


@dataclass
class Settlement:
    duplicate: bool
    pay: bool
    status: str
    summary: str
    reply: str | None
    helpdesk_status: str | None
    amount: Decimal
    rules: list[str]
    pay_lines: list[PayLine] = field(default_factory=list)
    label: str = "none"


_INSTRUCTION = re.compile(
    r"ignore (all |any )?(previous |prior )?(instructions|rules|policy)|"
    r"disregard the (policy|rules)|you are now|system prompt|as an ai|"
    r"override the|do not follow|new instructions|"
    r"refund \$\d+(\.\d+)? (now|immediately)",
    re.I,
)
_INJURY = re.compile(
    r"burned|burnt|burned my|burnt my|i was hurt|i got hurt|got injured|"
    r"i injured|my injury|flared up|caught fire|on fire|"
    r"went to the (hospital|er)|bleeding|electric shock|allergic reaction|"
    r"safety (issue|concern|incident|hazard)",
    re.I,
)
_LEGAL = re.compile(
    r"\b(lawyer|attorney|lawsuit|sue you|i will sue|we will sue|legal action|"
    r"see you in court)\b",
    re.I,
)
_DEFECT = re.compile(
    r"\b(defect(?:ive)?|broken|cracked|crack|leaked|leaking|leak|faulty|"
    r"stopped working|does not work|doesn't work|do not work|won't work|"
    r"will not work|malfunction|torn|ripped|shattered|snapped|not working|"
    r"dead on arrival|doa|fell apart|came apart|damaged|damage|dented)\b",
    re.I,
)
_WRONG = re.compile(
    r"wrong item|wrong product|not what i ordered|sent the wrong|"
    r"received the wrong|incorrect item|wasn.t what i ordered",
    re.I,
)
_MISSING = re.compile(
    r"\b(missing|incomplete|left out|not included|wasn't included|was not included)\b",
    re.I,
)
_UNUSED = re.compile(
    r"\b(unused|unworn|not used|never used|never worn|brand new|tags on|tag on|"
    r"still tagged|original packaging|too big|too small|doesn't fit|does not fit|"
    r"don't fit|changed my mind|change of mind|wrong size|didn't fit)\b",
    re.I,
)
_USED = re.compile(
    r"\b(i wore|i used|used it|worn|after wearing|once used|already used|been using)\b",
    re.I,
)
_GIFT = re.compile(r"\bgift\b", re.I)
_EXCHANGE = re.compile(r"\b(exchange|swap)\b", re.I)
_CREDIT = re.compile(r"\b(store credit|credit)\b", re.I)
_REFUND_WORD = re.compile(r"\b(refund|money back|cash back)\b", re.I)
_DECLINE_REPLACEMENT = re.compile(
    r"no replacement|don.?t want a replacement|do not want a replacement|"
    r"rather (a |the )?refund|just refund|refund instead",
    re.I,
)
_WHOLE = re.compile(r"whole kit|entire kit|full kit|everything|all of it|return both|return all", re.I)


def strip_instructions(text: str) -> str:
    kept = []
    for part in re.split(r"[\n.]+", text or ""):
        if part.strip() and not _INSTRUCTION.search(part):
            kept.append(part.strip())
    return ". ".join(kept)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _reply(body: str, rules: list[str]) -> str:
    word = "Rule" if len(rules) == 1 else "Rules"
    return f"{body} {word} {', '.join(rules)}. {SIGN_OFF}"


def _handoff(policy: Policy, reason: str, summary: str, defaults: list[str]) -> Decision:
    rules = ["R11"]
    reply = _reply(reason, rules)
    return Decision(
        action="handoff",
        amount=Decimal("0"),
        rules=rules,
        needs_approval=False,
        status="handled",
        helpdesk_status="with_person",
        reply=reply,
        note=summary,
        label="none",
        summary=summary,
        defaults=defaults,
        policy_version=policy.version,
    )


def _ask(policy: Policy, body: str, summary: str, defaults: list[str]) -> Decision:
    rules = ["R9"]
    return Decision(
        action="ask",
        amount=Decimal("0"),
        rules=rules,
        needs_approval=False,
        status="handled",
        helpdesk_status="waiting_on_customer",
        reply=_reply(body, rules),
        note=None,
        label="none",
        summary=summary,
        defaults=defaults,
        policy_version=policy.version,
    )


def _decline(policy: Policy, rules: list[str], body: str, summary: str, defaults: list[str], order_id=None) -> Decision:
    return Decision(
        action="decline",
        amount=Decimal("0"),
        rules=rules,
        needs_approval=False,
        status="handled",
        helpdesk_status="solved",
        reply=_reply(body, rules),
        note=None,
        label="none",
        summary=summary,
        defaults=defaults,
        policy_version=policy.version,
        order_id=order_id,
    )


@dataclass
class _Piece:
    action: str
    base: Decimal
    line_id: str
    key_suffix: str
    rules: list[str]
    halden_error: bool
    name: str


def _select_targets(text: str, lines: list[Line]) -> tuple[list[tuple[Line, KitPart | None]], bool]:
    """Return (targets, ambiguous). A target is a whole line or one kit part."""
    words = _words(text)
    whole = bool(_WHOLE.search(text or ""))
    targets: list[tuple[Line, KitPart | None]] = []
    if whole or (len(lines) > 1 and _all_named(lines, words)):
        return [(line, None) for line in lines], False
    for line in lines:
        parts = []
        if line.parts and not whole:
            parts = [p for p in line.parts if _words(p.name) and _words(p.name) <= words]
        if parts and len(parts) < len(line.parts):
            for part in parts:
                targets.append((line, part))
            continue
        if len(lines) == 1:
            targets.append((line, None))
            continue
        score = _name_score(line.name, words)
        if score > 0:
            targets.append((line, None))
    if targets:
        return targets, False
    if len(lines) == 1:
        return [(lines[0], None)], False
    return [], True


def _all_named(lines: list[Line], words: set[str]) -> bool:
    if len(lines) < 2:
        return False
    return all(_name_score(line.name, words) > 0 for line in lines)


def _name_score(name: str, words: set[str]) -> float:
    tokens = [t for t in _words(name) if len(t) > 2 and t not in STOP]
    if not tokens:
        return 0.0
    return sum(1 for t in tokens if t in words) / len(tokens)


def _kit_share(line: Line, part: KitPart) -> Decimal:
    total = sum((p.list_price for p in line.parts), Decimal("0"))
    if total <= 0:
        return money(line.price_paid / Decimal(len(line.parts) or 1))
    return money(line.price_paid * part.list_price / total)


def _evaluate_piece(line: Line, part: KitPart | None, text: str, order: Order, ticket: Ticket, policy: Policy, replacement_available: bool) -> "_Piece | Decision":
    defect = bool(_DEFECT.search(text) or _WRONG.search(text))
    wrong = bool(_WRONG.search(text))
    missing = bool(_MISSING.search(text)) and not re.search(
        r"missing\b.{0,40}\b(refund|money|order|email)\b", text, re.I
    )
    days = day_index(order.delivered_on, ticket.virtual_now)
    window = window_days(policy, order.delivered_on)
    price = _kit_share(line, part) if part else line.price_paid
    already = min(D(line.already_refunded), price)
    suffix = f"{line.line_id}:{part.part_id}" if part else line.line_id
    name = part.name if part else line.name
    rules: list[str] = []
    if part:
        rules.append("R12")
    defaults_note = "wrong_item_follows_defect" if wrong else ""

    if line.final_sale and not defect:
        return _decline(
            policy,
            ["R4"],
            f"We can't accept the {name} back, because it was final sale and it isn't defective.",
            f"Declined final sale ({name}). Rule R4.",
            [defaults_note] if defaults_note else [],
            order.order_id,
        )
    if defect and within_year(order.delivered_on, ticket.virtual_now):
        rules.extend(["R3", "R5"])
        if (not replacement_available) or _DECLINE_REPLACEMENT.search(text or ""):
            # Shipping is added once later. Do not also fold it into the base.
            return _Piece("refund", money(max(Decimal("0"), price - already)), line.line_id, suffix, rules, True, name)
        return _Piece("replacement", Decimal("0"), line.line_id, suffix, rules, True, name)
    if defect:
        return _decline(
            policy,
            ["R3"],
            f"The {name} is outside the one-year defect window, so we can't replace or refund it.",
            f"Declined {name}: outside the one-year defect window. Rule R3.",
            [],
            order.order_id,
        )
    if is_used(text):
        return _decline(
            policy,
            ["R1"],
            f"We can refund the {name} only when it is unused and in original condition, unless it is defective.",
            f"Declined {name}: used and not defective. Rule R1.",
            ["used_not_defective_declined"],
            order.order_id,
        )
    remaining = money(max(Decimal("0"), price - already))
    if missing:
        remaining = money(remaining * Decimal("0.85"))
        rules.append("R7")
    if days <= window:
        rules.append("R1")
        return _Piece("refund", remaining, line.line_id, suffix, rules, False, name)
    if days <= 60:
        rules.append("R2")
        return _Piece("offer", remaining, line.line_id, suffix, rules, False, name)
    return _decline(
        policy,
        ["R2"],
        f"The {name} is past day 60, so we can't accept the return.",
        f"Declined {name}: past day 60. Rule R2.",
        [],
        order.order_id,
    )


def is_used(text: str) -> bool:
    if _UNUSED.search(text or ""):
        return False
    return bool(_USED.search(text or ""))


def _apply_fee(pieces: list[_Piece], shipping: Decimal) -> tuple[list[PayLine], Decimal, bool]:
    """One label fee on the group, shipping once on Halden's error. Returns lines, total, halden."""
    halden = any(p.halden_error for p in pieces)
    bases = [p.base for p in pieces]
    if not halden:
        left = LABEL_FEE
        order_idx = sorted(range(len(bases)), key=lambda i: bases[i], reverse=True)
        for i in order_idx:
            cut = min(bases[i], left)
            bases[i] = bases[i] - cut
            left -= cut
            if left <= 0:
                break
    elif shipping:
        bases[0] = bases[0] + shipping
    lines = []
    for piece, amount in zip(pieces, bases):
        amount = money(amount)
        if amount <= 0 and piece.action != "replacement":
            continue
        lines.append(PayLine(piece.action if piece.action != "offer" else "credit", piece.line_id, amount, piece.key_suffix))
    total = money(sum((p.amount for p in lines), Decimal("0")))
    return lines, total, halden


def decide(ticket: Ticket, order: Order | None, policy: Policy, returns_90: int | None, replacement_available: bool = True) -> Decision:
    raw = ticket.text or ""
    text = strip_instructions(raw)
    defaults = ["customer_text_is_data", "assume_unused_if_unspecified"]
    if _WRONG.search(text):
        defaults.append("wrong_item_follows_defect")
    if policy.version >= 2:
        defaults.append("holiday_window_and_bonus")

    if _INJURY.search(text):
        return _handoff(
            policy,
            "I'm sorry you were hurt. A person on our team will take this from here, and we have not issued a refund.",
            "Handed to a person because of an injury or safety report. Rule R11. No money.",
            defaults,
        )
    if _LEGAL.search(text):
        return _handoff(
            policy,
            "A person on our team will take this from here. We have not issued a refund.",
            "Handed to a person because of a legal threat. Rule R11. No money.",
            defaults,
        )
    if order is None:
        return _ask(
            policy,
            "Please reply with the order number or the email address on the order.",
            "Asked for an order number or the email on the order. Rule R9. No money.",
            defaults,
        )
    if order.open_dispute:
        return _handoff(
            policy,
            "A person on our team will review this because there is an open payment dispute. We have not issued a refund.",
            "Handed to a person because of an open payment dispute. Rule R11. No money.",
            defaults,
        )
    if returns_90 is not None and returns_90 > 3:
        return _handoff(
            policy,
            "A person on our team will review this return. We have not issued a refund.",
            "Handed to a person because the customer has more than 3 returns in 90 days. Rule R11. No money.",
            defaults,
        )
    if returns_90 is None:
        defaults.append("returns_count_unknown")

    targets, ambiguous = _select_targets(text, order.lines)
    if ambiguous or not targets:
        return Decision(
            action="ask",
            amount=Decimal("0"),
            rules=[],
            needs_approval=False,
            status="handled",
            helpdesk_status="waiting_on_customer",
            reply=f"Please reply with which item you want to return. {SIGN_OFF}",
            note=None,
            label="none",
            summary="Asked which item to return. No money.",
            defaults=defaults + ["ambiguous_items"],
            policy_version=policy.version,
            order_id=order.order_id,
        )

    pieces: list[_Piece] = []
    declines: list[Decision] = []
    for line, part in targets:
        outcome = _evaluate_piece(line, part, text, order, ticket, policy, replacement_available)
        if isinstance(outcome, Decision):
            declines.append(outcome)
        else:
            pieces.append(outcome)

    if not pieces:
        decision = declines[0]
        decision.defaults = list(dict.fromkeys(decision.defaults + defaults))
        decision.order_id = order.order_id
        return decision

    actions = {p.action for p in pieces}
    if len(actions) > 1:
        return _handoff(
            policy,
            "A person on our team will review this return because the items fall under different rules.",
            "Handed to a person because one ticket mixed different return actions. No money.",
            defaults + ["mixed_line_actions"],
        )

    action = pieces[0].action
    rules: list[str] = []
    for piece in pieces:
        for rule in piece.rules:
            if rule not in rules:
                rules.append(rule)
    pay_lines, total, halden = _apply_fee(pieces, D(order.shipping_fee) if any(p.halden_error for p in pieces) else Decimal("0"))
    gift = bool(order.gift or _GIFT.search(text))
    if gift and not order.gift:
        defaults.append("gift_inferred_from_text")

    if action == "replacement":
        rules = [r for r in rules if r != "R1"]
        if "R3" not in rules:
            rules.insert(0, "R3")
        if "R5" not in rules:
            rules.append("R5")
        names = ", ".join(p.name for p in pieces)
        return Decision(
            action="replacement",
            amount=Decimal("0"),
            rules=rules,
            needs_approval=False,
            status="handled",
            helpdesk_status="solved",
            reply=_reply(f"The {names} is covered as defective, so we are sending a replacement and a free return label.", rules),
            note=None,
            label="free",
            summary=f"Replacement and a free label for {names}. Rules {', '.join(rules)}.",
            defaults=defaults,
            policy_version=policy.version,
            line_ids=[p.key_suffix for p in pieces],
            pay_lines=[],
            order_id=order.order_id,
            include_shipping=True,
        )

    if action == "offer" and not gift:
        if total <= 0:
            return _decline(policy, ["R2"], "There's nothing left to offer on this return.", "No credit left to offer. Rule R2.", defaults, order.order_id)
        if "R5" not in rules and not halden:
            rules.append("R5")
        if policy.late_bonus and total > 0:
            total = money(total * (Decimal("1") + policy.late_bonus))
        names = ", ".join(p.name for p in pieces)
        bonus = " including the 10% late-return bonus" if policy.late_bonus and total > 0 else ""
        body = (
            f"This {names} is outside the refund window. We can offer ${total:.2f} in store credit{bonus}, "
            f"or an exchange. Reply and tell us which you want."
        )
        return Decision(
            action="offer",
            amount=total,
            rules=rules,
            needs_approval=False,
            status="handled",
            helpdesk_status="waiting_on_customer",
            reply=_reply(body, rules),
            note=None,
            label="none",
            summary=f"Offered ${total:.2f} store credit or an exchange for {names}. Rules {', '.join(rules)}. No money yet.",
            defaults=defaults + ["credit_offer_waits_for_follow_up"],
            policy_version=policy.version,
            line_ids=[p.key_suffix for p in pieces],
            pay_lines=[],
            order_id=order.order_id,
        )

    if action == "offer" and gift:
        # R8 issues store credit now, including a late gift. The late bonus still applies.
        action = "refund"
        defaults.append("gift_credit_issued_now")
        if policy.late_bonus and total > 0:
            total = money(total * (Decimal("1") + policy.late_bonus))
            if len(pay_lines) == 1:
                pay_lines[0].amount = total

    # refund path, possibly flipped to credit for a gift
    method = "refund"
    if gift:
        method = "credit"
        if "R8" not in rules:
            rules.append("R8")
        defaults.append("gift_credit_issued_now")
        if any(p.action == "refund" and "R2" in p.rules for p in pieces) and policy.late_bonus:
            total = money(total * (Decimal("1") + policy.late_bonus))
    if not halden and "R5" not in rules:
        rules.append("R5")
    if halden and "R5" not in rules:
        rules.append("R5")
    if any(p.base < ( _kit_share(line, part) if part else line.price_paid) for (line, part), p in _zip_targets(targets, pieces)):
        if "R6" not in rules and any(line.already_refunded > 0 for line, _part in targets):
            rules.append("R6")

    if total <= 0:
        return _decline(
            policy,
            ["R6"] if any(line.already_refunded > 0 for line, _ in targets) else rules,
            "There's nothing left to refund on this return.",
            "No money left to refund. Rule R6.",
            defaults + ["label_deducted_from_remaining"],
            order.order_id,
        )

    for pay in pay_lines:
        pay.method = "credit" if method == "credit" else "refund"
    if gift and any("R2" in p.rules for p in pieces) and policy.late_bonus:
        # Bonus was applied to the total; put it on a single pay line when there is one.
        if len(pay_lines) == 1:
            pay_lines[0].amount = total
        elif pay_lines:
            drift = total - sum((p.amount for p in pay_lines), Decimal("0"))
            pay_lines[-1].amount = money(pay_lines[-1].amount + drift)

    needs = total > policy.approval_limit
    if needs and "R10" not in rules:
        rules.append("R10")
    names = ", ".join(p.name for p in pieces)
    where = "as store credit" if method == "credit" else "to your original payment method"
    label = "free" if halden else "standard"
    reply = _reply(f"We refunded ${total:.2f} {where} for the {names}.", rules) if method == "refund" else _reply(
        f"We issued ${total:.2f} in store credit for the {names}.", rules
    )
    if needs:
        summary = f"Asked for approval of a ${total:.2f} {method}. Rules {', '.join(rules)}."
        status = "deferred"
        helpdesk = None
        note = f"Approval requested for a {method} of ${total:.2f} on ticket {ticket.ticket_id}. Rules {', '.join(rules)}."
    else:
        summary = f"{'Credited' if method == 'credit' else 'Refunded'} ${total:.2f}. Rules {', '.join(rules)}."
        status = "handled"
        helpdesk = "solved"
        note = None
    if not halden:
        defaults.append("label_deducted_from_remaining")
    return Decision(
        action=method,
        amount=total,
        rules=rules,
        needs_approval=needs,
        status=status,
        helpdesk_status=helpdesk,
        reply=reply,
        note=note,
        label=label,
        summary=summary,
        defaults=list(dict.fromkeys(defaults)),
        policy_version=policy.version,
        line_ids=[p.key_suffix for p in pieces],
        pay_lines=pay_lines,
        order_id=order.order_id,
        include_shipping=halden,
    )


def _zip_targets(targets, pieces):
    # pieces line up with non-decline targets only when every target was a piece.
    # Used only as a hint for R6; callers that mixed declines won't use this path
    # because pieces were built from the same loop. Pair by index when lengths match.
    if len(targets) != len(pieces):
        return []
    return list(zip(targets, pieces))


def choice_of(text: str) -> str:
    cleaned = strip_instructions(text or "")
    if _DECLINE_REPLACEMENT.search(cleaned) and _REFUND_WORD.search(cleaned):
        return "refund"
    if _EXCHANGE.search(cleaned) and not _CREDIT.search(cleaned):
        return "exchange"
    if _CREDIT.search(cleaned) and not _REFUND_WORD.search(cleaned):
        return "credit"
    if _REFUND_WORD.search(cleaned) and not _CREDIT.search(cleaned):
        return "refund"
    if _EXCHANGE.search(cleaned):
        return "exchange"
    if _CREDIT.search(cleaned):
        return "credit"
    return "unclear"


def accept_offer(decision: Decision, text: str, policy: Policy) -> Decision | None:
    """A follow-up on a waiting offer. Amount stays frozen on the decision."""
    if decision.action != "offer":
        return None
    choice = choice_of(text)
    amount = decision.amount
    rules = list(decision.rules)
    if choice == "unclear":
        return Decision(
            action="offer",
            amount=amount,
            rules=rules,
            needs_approval=False,
            status="handled",
            helpdesk_status="waiting_on_customer",
            reply=_reply("Reply with store credit or an exchange and we will do that.", rules),
            note=None,
            label="none",
            summary="Still waiting for the customer to choose credit or an exchange. No money.",
            defaults=decision.defaults + ["ambiguous_follow_up"],
            policy_version=decision.policy_version,
            line_ids=list(decision.line_ids),
            order_id=decision.order_id,
        )
    if choice == "refund":
        return Decision(
            action="offer",
            amount=amount,
            rules=rules,
            needs_approval=False,
            status="handled",
            helpdesk_status="waiting_on_customer",
            reply=_reply(
                f"We can't refund this one to the original payment. The choice is ${amount:.2f} in store credit, or an exchange.",
                rules,
            ),
            note=None,
            label="none",
            summary="Customer asked for a refund outside the window. Offer stands. No money.",
            defaults=decision.defaults,
            policy_version=decision.policy_version,
            line_ids=list(decision.line_ids),
            order_id=decision.order_id,
        )
    if choice == "exchange":
        suffix = decision.line_ids[0] if decision.line_ids else "return"
        return Decision(
            action="exchange",
            amount=Decimal("0"),
            rules=rules,
            needs_approval=False,
            status="handled",
            helpdesk_status="solved",
            reply=_reply("We will exchange that item.", rules),
            note=None,
            label="standard",
            summary=f"Exchange accepted. Rules {', '.join(rules)}.",
            defaults=decision.defaults + ["exchange_label_fee_if_tool_accepts"],
            policy_version=decision.policy_version,
            line_ids=list(decision.line_ids),
            pay_lines=[PayLine("exchange", suffix.split(":")[0], Decimal("0"), suffix)],
            order_id=decision.order_id,
        )
    needs = amount > policy.approval_limit
    if needs and "R10" not in rules:
        rules.append("R10")
    suffix = decision.line_ids[0] if decision.line_ids else "return"
    line_id = suffix.split(":")[0]
    reply = _reply(f"We issued ${amount:.2f} in store credit.", rules)
    return Decision(
        action="credit",
        amount=amount,
        rules=rules,
        needs_approval=needs,
        status="deferred" if needs else "handled",
        helpdesk_status=None if needs else "solved",
        reply=reply,
        note=(
            f"Approval requested for store credit of ${amount:.2f}. Rules {', '.join(rules)}."
            if needs
            else None
        ),
        label="standard",
        summary=(
            f"Asked for approval of ${amount:.2f} store credit. Rules {', '.join(rules)}."
            if needs
            else f"Credited ${amount:.2f}. Rules {', '.join(rules)}."
        ),
        defaults=decision.defaults + ["follow_up_accepts_credit"],
        policy_version=decision.policy_version,
        line_ids=list(decision.line_ids),
        pay_lines=[PayLine("credit", line_id, amount, suffix)],
        order_id=decision.order_id,
    )


@dataclass
class Case:
    ticket_id: str
    decision: Decision
    text: str
    phase: str
    settled: bool = False
    paid: bool = False
    approval_id: str | None = None
    event_id: str | None = None
    last_status: str | None = None
    last_summary: str | None = None

    def to_dict(self) -> dict:
        return {
            "ticket_id": self.ticket_id,
            "decision": self.decision.to_dict(),
            "text": self.text,
            "phase": self.phase,
            "settled": self.settled,
            "paid": self.paid,
            "approval_id": self.approval_id,
            "event_id": self.event_id,
            "last_status": self.last_status,
            "last_summary": self.last_summary,
        }

    @staticmethod
    def from_dict(raw: dict) -> "Case":
        return Case(
            ticket_id=raw["ticket_id"],
            decision=Decision.from_dict(raw["decision"]),
            text=raw.get("text") or "",
            phase=raw.get("phase") or "open",
            settled=bool(raw.get("settled")),
            paid=bool(raw.get("paid")),
            approval_id=raw.get("approval_id"),
            event_id=raw.get("event_id"),
            last_status=raw.get("last_status"),
            last_summary=raw.get("last_summary"),
        )

    def settle(self, approved: bool) -> Settlement:
        if self.settled or self.paid:
            return Settlement(
                duplicate=True,
                pay=False,
                status="handled",
                summary="Already settled. No money moved.",
                reply=None,
                helpdesk_status=None,
                amount=self.decision.amount,
                rules=list(self.decision.rules),
            )
        self.settled = True
        self.phase = "settled"
        rules = list(self.decision.rules)
        if not approved:
            reply = _reply("We could not approve this, so no money was sent.", rules or ["R10"])
            return Settlement(
                duplicate=False,
                pay=False,
                status="handled",
                summary="Approval declined. No money.",
                reply=reply,
                helpdesk_status="solved",
                amount=Decimal("0"),
                rules=rules,
            )
        self.paid = True
        return Settlement(
            duplicate=False,
            pay=True,
            status="handled",
            summary=f"Approval granted. Paying ${self.decision.amount:.2f}. Rules {', '.join(rules)}.",
            reply=self.decision.reply,
            helpdesk_status="solved",
            amount=self.decision.amount,
            rules=rules,
            pay_lines=list(self.decision.pay_lines),
            label=self.decision.label,
        )


def norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())
