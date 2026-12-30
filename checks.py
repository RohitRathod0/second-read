"""The gate. Plain code decides what the agent may do. The model never scores itself."""
import re

from pydantic import BaseModel

from contract_io import locate
from tools import PLAYBOOK, breaks_limit, parts_of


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


def overlaps(a, b):
    return a[0] < b[1] and b[0] < a[1]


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
            if overlaps(span, other):
                a, b = locate(texts[k.clause_id], k.quote) or other, locate(texts[t.clause_id], t.quote) or span
                quote = texts[k.clause_id][min(a[0], b[0]):max(a[1], b[1])]
                reason = k.reason if t.reason in k.reason else f"{k.reason} {t.reason}"
                both = k.covered_by if k.covered_by == t.covered_by else None
                kept[n] = k.model_copy(update={"quote": quote, "reason": reason, "covered_by": both})
                break
        else:
            kept.append(t)
    return kept


def merge_overlaps(findings, terms, texts):
    """One passage, one card. Stretches a finding's quote over any gap check term it overlaps, and returns the
    terms that still need their own card.

    A quote never grows into another finding, or into another paragraph, because an edit there could not be placed.
    Findings that meet their rule get no edit, so a term on the same words keeps its own card and is not hidden.
    """
    terms, moved = list(terms), True
    while moved:
        moved = False
        for t in terms:
            text = texts[t.clause_id]
            span = locate(text, t.quote)
            here = [(f, s) for f in findings if f.clause_id == t.clause_id and (s := locate(text, f.quote))]
            hits = [(f, s) for f, s in here if f.verdict != "compliant" and span and overlaps(s, span)]
            if not hits:
                continue
            left = [span]
            for f, (start, end) in hits:
                others = [s for g, s in ((g, locate(text, g.quote)) for g, _ in here if g is not f) if s]
                low = max([text.rfind("\n", 0, start) + 1] + [b for _, b in others if b <= start])
                line_end = text.find("\n", end)
                high = min([line_end if line_end >= 0 else len(text)] + [a for a, _ in others if a >= end])
                new = max(low, min(start, span[0])), min(high, max(end, span[1]))
                f.quote = text[slice(*new)].strip()
                f.also.append(t.reason)
                left = [p for a, b in left for p in ((a, min(b, new[0])), (max(a, new[1]), b)) if p[0] < p[1]]
            terms.remove(t)
            terms += [t.model_copy(update={"quote": q}) for a, b in left
                      if len(re.findall(r"\w+", q := text[a:b].strip(" .,;:\n"))) > 1]
            moved = True
            break
    return terms


def severity(rule):
    """How serious a finding is, from the playbook's authority setting. The model has no say."""
    if not rule:
        return "Not rated by the playbook"
    return "Minor, negotiable" if rule["authority"] == "suggest" else "Serious"


def _number_in_quote(item, limit):
    v = item.contract_value
    return v is not None and v in numbers(item.quote) and any(u in item.quote.lower() for u in limit["units"])


def _other_side(item, rule):
    """What the number means when the rule was written for the opposite side. Explains only, never decides."""
    other, limit = rule.get("other_side"), rule.get("limit")
    if not other or not limit or not _number_in_quote(item, limit):
        return None
    def amount(n):
        return f"{n:g} {limit['units'][0]}{'' if n == 1 else 's'}"
    v, bound = item.contract_value, other["value"]
    low = other["op"] == "min"
    ends = f"The playbook only sets a {'maximum' if limit['op'] == 'max' else 'minimum'}, so a person must confirm."
    if v < bound if low else v > bound:
        return f"Likely deviation: {amount(v)} is {'below' if low else 'above'} {amount(bound)}. {other['note']} {ends}"
    return f"Probably fine: {amount(v)} is not {'below' if low else 'above'} {amount(bound)}. {ends}"


def not_for_this_case(item, rule, second_party):
    """Why the rule cannot be used here, or None. second_party: the second model's own answer to the rule's question."""
    if rule.get("applies_if"):
        first, second = SIDE[item.limited_party], SIDE.get(second_party)
        if second is None:
            return f"The reviewer says this clause limits {first}, and the second model was not available to confirm it"
        if item.limited_party != second_party:
            return f"The reviewer says this clause limits {first}, but the second model says it limits {second}"
        if not rule_applies(rule, second_party):
            if second_party == "counterparty" and (reading := _other_side(item, rule)):
                return reading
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
    if not _number_in_quote(item, limit):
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


def _invented(replacement, known, numbers_from=None):
    """Numbers and names in the new wording that come from nowhere. A blank such as [RATE] is not a name."""
    problems = []
    new_numbers = numbers(replacement) - numbers(known if numbers_from is None else numbers_from)
    if new_numbers:
        problems.append("it adds a number from nowhere: " + ", ".join(f"{n:g}" for n in sorted(new_numbers)))
    words = set(re.findall(r"\w+", known.lower()))
    new_names = {n for n in _names(re.sub(r"\[[^\]]*\]", "", replacement)) if n.lower() not in words}
    if new_names:
        problems.append("it adds a name from nowhere: " + ", ".join(sorted(new_names)))
    return problems


_WORD = (r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen"
         r"|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|half)")
_NUMBER = re.compile(rf"\b{_WORD}(?:[\s-]+{_WORD})*\s*\(\d[\d,.]*\)"  # thirty (30)
                     rf"|\b{_WORD}(?:[\s-]+{_WORD})*(?=\s+(?:per\s?cent|business|calendar|days?|weeks?|months?|years?)\b)"
                     r"|\d[\d,]*(?:\.\d+)?", re.I)


def blank_numbers(quote, suggestion):
    """Replace each number that is not in the quoted words with [NUMBER], so a person has to choose it.

    Only the quoted words count. Elsewhere in the contract even a clause number would look like a source.
    """
    known = {m[0].lower() for m in _NUMBER.finditer(quote)}
    def swap(m):
        if m[0].lower() in known or (m[0][0].isdigit() and numbers(m[0]) <= numbers(quote)):
            return m[0]
        before = suggestion[:m.start()]
        return "NUMBER" if before.count("[") > before.count("]") else "[NUMBER]"
    return _NUMBER.sub(swap, suggestion)


def suggestion_problems(item, replacement, contract_text):
    """Problems in wording for a term no rule covers. Blanks are welcome here."""
    if not replacement or replacement == item.quote:
        return ["there is no edit"]
    # A number from elsewhere, even a clause number, would be a choice nobody made. Only the quoted words count.
    return _invented(replacement, contract_text, numbers_from=item.quote)


def draft_problems(item, replacement, rule, contract_text, edited_clause):
    """Problems code can find in a proposed edit. edited_clause: the clause with the edit in place."""
    if not replacement or replacement == item.quote:
        return ["there is no edit"]
    problems = ["it has a blank to fill in"] if "[" in replacement else []
    problems += _invented(replacement, contract_text + " " + rule["rule"])
    for part, words in parts_of(rule).items():
        # Proves only that the point is mentioned. Whether it is right is for the second model.
        if words and not re.search(rf"\b(?:{'|'.join(map(re.escape, words))})\b", edited_clause, re.I):
            problems.append(f"it never mentions {' or '.join(words)}, which this needs: {part.rstrip('.')}")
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


def check_edit(item, replacement, rule, contract_text, edited_clause, verdicts):
    name = "Edit fixes the problem"
    if rule.get("needs_fact"):
        return Check(name=name, passed=False, note=f"Someone must decide {rule['needs_fact']}")
    problems = draft_problems(item, replacement, rule, contract_text, edited_clause) + second_problems(verdicts)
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
