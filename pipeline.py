"""Runs the agents in order and returns a Review."""
import logging
import time

from pydantic import BaseModel

import agents
import checks as gatekeeper
import llm
from contract_io import Clause, locate, split_clauses
from tools import PLAYBOOK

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
    items += agents.other_terms(clauses, role, lambda n, o: on_event("Gap check", n, o))
    for i in items:  # keep the contract's own capitals and punctuation
        span = locate(by_id[i.clause_id].text, i.quote)
        if span:
            i.quote = by_id[i.clause_id].text[slice(*span)]
        if i.rule_id != "none" and not gatekeeper.rule_applies(PLAYBOOK[i.rule_id], i.limited_party):
            i.verdict = "unclear"  # the rule was not written for this case, but still draft wording
    named = {f"F{n}": i for n, i in enumerate(items, 1)}
    ruled = {k: i for k, i in named.items() if i.rule_id != "none"}
    to_edit = {k: i for k, i in ruled.items()
               if i.verdict in ("breach", "unclear") and locate(by_id[i.clause_id].text, i.quote)}

    def parts(k):
        rule = PLAYBOOK[ruled[k].rule_id]
        return rule.get("parts") or [rule["rule"]]

    def on_edit(k):
        """The second model's verdict on our edit, one for each part of the rule."""
        return {p: o.verdict if (o := opinions.get((k, "edit", p))) else None for p in parts(k)}

    def problems(k):
        i = to_edit[k]
        judged = {p: v for p, v in on_edit(k).items() if v}
        return (gatekeeper.draft_problems(i, edits.get(k, ""), PLAYBOOK[i.rule_id], text)
                + gatekeeper.second_problems(judged))

    def draft(keys, notes):
        return agents.draft([{
            "id": k, "clause": by_id[ruled[k].clause_id].text, "quote": ruled[k].quote,
            "rule": PLAYBOOK[ruled[k].rule_id]["rule"], "parts": parts(k), "reason": ruled[k].reason, "problems": notes.get(k, []),
        } for k in keys], role, lambda n, o: on_event("Drafter", n, o))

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
        return {(k, "edit", p): (_apply(by_id[ruled[k].clause_id], ruled[k], edits[k]), p, question(k))
                for k in keys if edits.get(k) for p in parts(k)}

    edits = draft(to_edit, {}) if to_edit else {}
    originals = {(k, "original"): (by_id[i.clause_id].text, PLAYBOOK[i.rule_id]["rule"], question(k))
                 for k, i in ruled.items()}
    opinions = second_opinion({**originals, **edited(to_edit)}) if ruled else {}

    # One retry for a bad draft. Skip rules that need a decision the agent cannot make.
    notes = {k: p for k in to_edit if not PLAYBOOK[to_edit[k].rule_id].get("needs_fact")
             and (p := problems(k))}
    if notes:
        edits.update({k: v for k, v in draft(notes, notes).items() if k in notes})
        opinions_left = {key: o for key, o in opinions.items() if not (key[1] == "edit" and key[0] in notes)}
        opinions = {**opinions_left, **second_opinion(edited(notes))} if opinions_left else {}

    findings = []
    for k, i in named.items():
        clause = by_id[i.clause_id]
        base = dict(id=k, clause_id=i.clause_id, quote=i.quote, verdict=i.verdict, reason=i.reason)
        if i.rule_id == "none":
            findings.append(Finding(**base, rule_id=None, title="Not covered by the playbook",
                                    checks=[gatekeeper.check_quote(i, clause)], route="needs_call",
                                    why_route="No playbook rule covers this term"))
            continue
        rule = PLAYBOOK[i.rule_id]
        second = opinions.get((k, "original"))
        done = [gatekeeper.check_quote(i, clause), gatekeeper.check_clear(i, rule, second and second.limited_party),
                gatekeeper.check_number(i, rule), gatekeeper.check_second(i, second and second.verdict)]
        if i.verdict == "breach":
            done.append(gatekeeper.check_edit(i, edits.get(k, ""), rule, text, on_edit(k)))
        route, why = gatekeeper.gate(i, done)
        findings.append(Finding(**base, rule_id=i.rule_id, title=rule["title"], replacement=edits.get(k, ""),
                                checks=done, route=route, why_route=why))

    for rid in PLAYBOOK.keys() - {i.rule_id for i in items}:
        findings.append(Finding(id=f"M-{rid}", clause_id=None, rule_id=rid, title=PLAYBOOK[rid]["title"],
                                verdict="missing", reason="The agent found no clause on this topic.",
                                route="needs_call", why_route="The contract may be silent on this rule"))

    models = {r: f"{llm.config(r)['name']} / " + ", ".join(used.get(r) or [llm.config(r)["model"]]) for r in llm.ROLES}
    return Review(role=role, clauses=clauses, findings=findings, models=models, warnings=warnings,
                  seconds=round(time.time() - t0, 1), created=time.strftime("%d %b %Y, %H:%M"))
