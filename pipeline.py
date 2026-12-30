"""Runs the agents in order and returns a Review."""
import logging
import time

from pydantic import BaseModel

import agents
import checks as gatekeeper
import llm
from contract_io import Clause, locate, split_clauses
from tools import PLAYBOOK, parts_of

log = logging.getLogger("second_read")


class Finding(BaseModel):
    id: str
    clause_id: str | None
    rule_id: str | None
    title: str
    quote: str = ""
    replacement: str = ""
    verdict: str
    reason: str
    checks: list[gatekeeper.Check] = []
    route: str  # ready, escalate, needs_call, meets
    why_route: str
    severity: str  # set by code from the playbook
    also: list[str] = []  # other concerns in the same passage


class Review(BaseModel):
    role: str
    clauses: list[Clause]
    findings: list[Finding]
    models: dict[str, str]
    warnings: list[str] = []
    seconds: float
    created: str


def _apply(clause, item, replacement):
    s, e = locate(clause.text, item.quote)
    return clause.text[:s] + replacement + clause.text[e:]


def run_review(text, role, on_event=lambda agent, name, output: None):
    t0 = time.time()
    used = llm.track_models()
    clauses = split_clauses(text)
    by_id = {c.id: c for c in clauses}
    warnings = []

    items = agents.review(clauses, role, lambda n, o: on_event("Reviewer", n, o))
    terms = agents.other_terms(clauses, role, lambda n, o: on_event("Gap check", n, o))
    for i in items + terms:  # keep the contract's own capitals and punctuation
        span = locate(by_id[i.clause_id].text, i.quote)
        if span:
            i.quote = by_id[i.clause_id].text[slice(*span)]
    said = {f"F{n}": i.verdict for n, i in enumerate(items, 1)}
    for i in items:
        if not gatekeeper.rule_applies(PLAYBOOK[i.rule_id], i.limited_party):
            i.verdict = "unclear"  # the rule was not written for this case, but still draft wording
    texts = {c.id: c.text for c in clauses}
    items += gatekeeper.merge_overlaps(items, gatekeeper.uncovered(terms, items, texts), texts)
    named = {f"F{n}": i for n, i in enumerate(items, 1)}  # rule findings come first, so `said` matches
    ruled = {k: i for k, i in named.items() if i.rule_id != "none"}
    found = {k for k, i in named.items() if locate(by_id[i.clause_id].text, i.quote)}
    to_edit = {k: i for k, i in ruled.items() if i.verdict in ("breach", "unclear") and k in found}
    to_suggest = {k: i for k, i in named.items() if i.rule_id == "none" and k in found}

    def parts(k):
        """What the edit must do: each part of the rule, and each other concern in the same passage."""
        return list(parts_of(PLAYBOOK[ruled[k].rule_id])) + [f"The text must not have this effect: {a}" for a in ruled[k].also]

    def on_edit(k):
        """The second model's verdict on our edit, one for each part of the rule."""
        return {p: o.verdict if (o := opinions.get((k, "edit", p))) else None for p in parts(k)}

    def clause_after(k):
        return _apply(by_id[named[k].clause_id], named[k], edits[k]) if edits.get(k) else ""

    def problems(k):
        i = named[k]
        if k in to_suggest:
            return gatekeeper.suggestion_problems(i, edits.get(k, ""), text)
        judged = {p: v for p, v in on_edit(k).items() if v}
        return (gatekeeper.draft_problems(i, edits.get(k, ""), PLAYBOOK[i.rule_id], text, clause_after(k))
                + gatekeeper.second_problems(judged))

    def draft(keys, notes):
        def job(k):
            i = named[k]
            out = {"id": k, "clause": by_id[i.clause_id].text, "quote": i.quote, "reason": i.reason, "problems": notes.get(k, [])}
            if k in ruled:
                rule = PLAYBOOK[i.rule_id]
                out |= {"rule": rule["rule"], "parts": list(parts_of(rule)), "other_concerns": i.also}
            return out
        new = agents.draft([job(k) for k in keys], role, lambda n, o: on_event("Drafter", n, o))
        for k in keys:
            if k in to_suggest:
                new[k] = gatekeeper.blank_numbers(named[k].quote, new[k])
        return {k: gatekeeper.tidy_end(by_id[named[k].clause_id].text, named[k].quote, new[k]) for k in keys}

    def second_opinion(texts):
        try:
            return agents.judge(texts, role, lambda n, o: on_event("Second opinion", n, o))
        except llm.LLMError:
            log.exception("Second opinion failed")
            warnings.append("The second model was not available, so its findings go to a person.")
            return {}

    def question(k):
        return PLAYBOOK[ruled[k].rule_id].get("question")

    def edited(keys):
        return {(k, "edit", p): (clause_after(k), p, question(k))
                for k in keys if edits.get(k) for p in parts(k)}

    edits = draft([*to_edit, *to_suggest], {}) if to_edit or to_suggest else {}
    originals = {(k, "original"): (by_id[i.clause_id].text, PLAYBOOK[i.rule_id]["rule"], question(k))
                 for k, i in ruled.items()}
    opinions = second_opinion({**originals, **edited(to_edit)}) if ruled else {}

    # One retry for a bad draft. Skip rules that need a decision the agent cannot make.
    notes = {k: p for k in [*to_edit, *to_suggest]
             if not (k in to_edit and PLAYBOOK[to_edit[k].rule_id].get("needs_fact")) and (p := problems(k))}
    if notes:
        edits.update({k: v for k, v in draft(notes, notes).items()})
        opinions_left = {key: o for key, o in opinions.items() if not (key[1] == "edit" and key[0] in notes)}
        again = edited(k for k in notes if k in to_edit)
        opinions = {**opinions_left, **(second_opinion(again) if again else {})} if opinions_left else {}
    for k in to_suggest:
        if problems(k):
            edits[k] = ""  # still invents a fact after the retry, so show no suggestion

    findings = []
    for k, i in named.items():
        clause = by_id[i.clause_id]
        base = dict(id=k, clause_id=i.clause_id, quote=i.quote, verdict=i.verdict, reason=i.reason, also=i.also,
                    replacement=edits.get(k, ""), severity=gatekeeper.severity(PLAYBOOK.get(i.rule_id)))
        if i.rule_id == "none":
            title, why = "Not covered by the playbook", "No playbook rule covers this term"
            if i.covered_by:
                title = "Not checked against a rule"
                why = f"The agent linked this to the {PLAYBOOK[i.covered_by]['title']} rule but did not review these words under it"
            findings.append(Finding(**base, rule_id=None, title=title, checks=[gatekeeper.check_quote(i, clause)],
                                    route="needs_call", why_route=why))
            continue
        rule = PLAYBOOK[i.rule_id]
        second = opinions.get((k, "original"))
        if problem := gatekeeper.not_for_this_case(i, rule, second and second.limited_party):
            base["reason"] = problem  # the reviewer's reason assumes the rule applies
        done = [gatekeeper.check_quote(i, clause), gatekeeper.check_clear(i, rule, second and second.limited_party),
                gatekeeper.check_number(i, rule), gatekeeper.check_second(said[k], second and second.verdict)]
        if i.verdict == "breach":
            done.append(gatekeeper.check_edit(i, edits.get(k, ""), rule, text, clause_after(k) if k in found else "", on_edit(k)))
        route, why = gatekeeper.gate(i, done)
        findings.append(Finding(**base, rule_id=i.rule_id, title=rule["title"],
                                checks=done, route=route, why_route=why))

    for rid in PLAYBOOK.keys() - {i.rule_id for i in items}:
        findings.append(Finding(id=f"M-{rid}", clause_id=None, rule_id=rid, title=PLAYBOOK[rid]["title"],
                                verdict="missing", reason="The agent found no clause on this topic.",
                                severity=gatekeeper.severity(PLAYBOOK[rid]),
                                route="needs_call", why_route="The contract may be silent on this rule"))

    models = {r: f"{llm.config(r)['name']} / " + ", ".join(used.get(r) or [llm.config(r)["model"]]) for r in llm.ROLES}
    return Review(role=role, clauses=clauses, findings=findings, models=models, warnings=warnings,
                  seconds=round(time.time() - t0, 1), created=time.strftime("%d %b %Y, %H:%M"))
