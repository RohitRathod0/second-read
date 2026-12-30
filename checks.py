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


def check_clear(item, rule):
    name = "Rule clearly applies"
    if item.verdict == "unclear":
        return Check(name=name, passed=False, note="The contract wording or the rule is not clear enough to decide")
    if rule.get("assumes") and item.assumption_holds != "yes":
        return Check(name=name, passed=False,
                     note=f"The rule is written for when {rule['assumes']}. That is not the case here, "
                          "so the playbook does not settle it")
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


def check_second(item, verdict):
    name = "Second model agrees"
    if verdict is None:
        return Check(name=name, passed=False, note="The second model was not available")
    ok = verdict == item.verdict
    return Check(name=name, passed=ok, note=f"It also said {verdict}" if ok else f"It said {verdict}, not {item.verdict}")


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


def check_edit(item, replacement, rule, contract_text, verdict):
    name = "Edit fixes the problem"
    if rule.get("needs_fact"):
        return Check(name=name, passed=False, note=f"Someone must decide {rule['needs_fact']}")
    problems = draft_problems(item, replacement, rule, contract_text)
    if verdict != "compliant":
        problems.append("the second model was not available" if verdict is None else f"the second model calls it {verdict}")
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
