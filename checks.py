"""The gate. Plain code decides what the agent may do. The model never scores itself."""
import re

from pydantic import BaseModel

from contract_io import locate
from tools import PLAYBOOK, breaks_limit


class Check(BaseModel):
    name: str
    passed: bool | None  # None = does not apply
    note: str


def numbers(text):
    return {float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)}


def _names(text):
    """Capitalised words that do not start a sentence."""
    return {m[1] for m in re.finditer(r"(?<![.!?:]\s)(?<!^)\b([A-Z][a-z]+)", text)}


def check_quote(item, clause):
    ok = locate(clause.text, item.quote) is not None
    return Check(name="Quote is in the contract", passed=ok,
                 note="Found word for word" if ok else "The quoted words are not in this clause")


def rule_applies(rule, party):
    """Was the rule written for this case? Decided by code from a fact, not by the model."""
    return not rule.get("applies_if") or party in rule["applies_if"]


SIDE = {"zycus": "only Zycus's liability", "counterparty": "only the other side's liability",
        "both": "both sides' liability", "not_applicable": "nobody's liability"}


def _span(text, quote):
    """Where the quote sits, not counting punctuation at its ends."""
    return locate(text, quote.strip(" .,;:"))


def uncovered(terms, findings, texts):
    """The gap check's terms that still need a person, one card for each.

    The model may say a rule covers a term. That only counts if the reviewer quoted the same text under that rule.
    """
    kept = []
    for t in terms:
        span = _span(texts[t.clause_id], t.quote)
        same_clause = [(f, _span(texts[f.clause_id], f.quote)) for f in findings if f.clause_id == t.clause_id]
        if span and any(s and (s[0] <= span[0] and span[1] <= s[1] if f.rule_id == t.covered_by
                               else s == span and f.verdict != "compliant") for f, s in same_clause):
            continue
        for n, k in enumerate(kept):
            other = _span(texts[k.clause_id], k.quote)
            if k.clause_id != t.clause_id or not span or not other:
                continue
            if (other[0] <= span[0] and span[1] <= other[1]) or (span[0] <= other[0] and other[1] <= span[1]):
                longer = max(k, t, key=lambda i: len(i.quote))
                reason = k.reason if t.reason in k.reason else f"{k.reason} {t.reason}"
                both = k.covered_by if k.covered_by == t.covered_by else None
                kept[n] = longer.model_copy(update={"reason": reason, "covered_by": both})
                break
        else:
            kept.append(t)
    return kept


def not_for_this_case(item, rule, second_party):
    """Why the rule cannot be used here, or None. second_party: the second model's own answer to the rule's question."""
    if rule.get("applies_if"):
        first, second = SIDE[item.limited_party], SIDE.get(second_party)
        if second is None:
            return f"The reviewer says this clause limits {first}, and the second model was not available to confirm it"
        if item.limited_party != second_party:
            return f"The reviewer says this clause limits {first}, but the second model says it limits {second}"
        if not rule_applies(rule, second_party):
            return (f"Both models say this clause limits {first}. The rule was written for "
                    + " or ".join(SIDE[p] for p in rule["applies_if"]) + ", so the playbook does not settle it")
    return None


def check_clear(item, rule, second_party=None):
    name = "Rule clearly applies"
    if problem := not_for_this_case(item, rule, second_party):
        return Check(name=name, passed=False, note=problem)
    if item.verdict == "unclear":
        return Check(name=name, passed=False, note="The contract wording or the rule is not clear enough to decide")
    return Check(name=name, passed=True, note="One rule applies and its meaning is clear")


def check_number(item, rule):
    name = "Code agrees on the number"
    limit = rule.get("limit")
    if not limit:
        return Check(name=name, passed=None, note="This rule has no number")
    v = item.contract_value
    if v is None:
        return Check(name=name, passed=False, note="The contract gives no number to compare")
    if v not in numbers(item.quote) or not any(u in item.quote.lower() for u in limit["units"]):
        return Check(name=name, passed=False, note=f"Could not find {v:g} {limit['units'][0]}s in the quoted words")
    broken = breaks_limit(item.rule_id, v)
    ok = broken == (item.verdict == "breach")
    side = "breaks" if broken else "meets"
    word = "maximum" if limit["op"] == "max" else "minimum"
    return Check(name=name, passed=ok,
                 note=f"{v:g} {side} the {word} of {limit['value']}" + ("" if ok else f", but the agent said {item.verdict}"))


def check_second(said, verdict):
    """said: the reviewer's own verdict, before code changed anything."""
    name = "Second model agrees"
    if verdict is None:
        return Check(name=name, passed=False, note="The second model was not available")
    ok = verdict == said
    return Check(name=name, passed=ok, note=f"It also said {verdict}" if ok else f"It said {verdict}, not {said}")


def tidy_end(clause_text, quote, replacement):
    """Make the end of an edit fit the text around it."""
    span, marks = locate(clause_text, quote), ".,;:"
    if not span or not replacement:
        return replacement
    after = clause_text[span[1]:span[1] + 1]
    if quote[-1] in marks and replacement[-1] not in marks:
        return replacement + quote[-1]
    if after and after in marks and quote[-1] not in marks:
        return replacement.rstrip(after)
    return replacement


def draft_problems(item, replacement, rule, contract_text):
    """Problems code can find in a proposed edit."""
    if not replacement or replacement == item.quote:
        return ["there is no edit"]
    problems = []
    if "[" in replacement:
        problems.append("it has a blank to fill in")
    known = contract_text + " " + rule["rule"]
    new_numbers = numbers(replacement) - numbers(known)
    if new_numbers:
        problems.append("it adds a number from nowhere: " + ", ".join(f"{n:g}" for n in sorted(new_numbers)))
    words = set(re.findall(r"\w+", known.lower()))
    new_names = {n for n in _names(replacement) if n.lower() not in words}
    if new_names:
        problems.append("it adds a name from nowhere: " + ", ".join(sorted(new_names)))
    limit = rule.get("limit")
    if limit:
        got = numbers(replacement)
        if limit["value"] not in got:
            problems.append(f"it does not state {limit['value']} as digits")
        if item.contract_value in got and breaks_limit(item.rule_id, item.contract_value):
            problems.append(f"it still contains {item.contract_value:g}")
    return problems


def second_problems(verdicts):
    """verdicts: {part of the rule: verdict or None}. Every part must be compliant."""
    return [f"the second model was not available for: {part}" if v is None else f"the second model calls it {v} for: {part}"
            for part, v in verdicts.items() if v != "compliant"]


def check_edit(item, replacement, rule, contract_text, verdicts):
    name = "Edit fixes the problem"
    if rule.get("needs_fact"):
        return Check(name=name, passed=False, note=f"Someone must decide {rule['needs_fact']}")
    problems = draft_problems(item, replacement, rule, contract_text) + second_problems(verdicts)
    return Check(name=name, passed=not problems,
                 note="The new wording meets the rule" if not problems else "In the new wording, " + "; ".join(problems))


def gate(item, checks):
    """Two questions: are we sure, and is the agent allowed to act alone?"""
    failed = [c for c in checks if c.passed is False]
    if failed:
        return "needs_call", failed[0].note
    if item.verdict == "compliant":
        return "meets", item.reason
    if PLAYBOOK[item.rule_id]["authority"] == "suggest":
        return "ready", "All checks passed and this is a routine rule"
    return "escalate", "All checks passed, but this rule needs senior approval"
