from pathlib import Path

import pytest

import llm
from fakes import EDITS, ITEMS, OTHER, FakeModels, item
from pipeline import run_review
from tools import PLAYBOOK

TEXT = (Path(__file__).parent.parent / "samples" / "northwind.txt").read_text(encoding="utf-8")


def run(monkeypatch, **kw):
    fake = FakeModels(**kw)
    monkeypatch.setattr(llm, "_call", fake)
    review = run_review(TEXT, "Customer")
    return review, {f.rule_id: f for f in review.findings if f.rule_id}, fake


def swap(rule, **changes):
    return [{**i, **changes} if i["rule_id"] == rule else i for i in ITEMS]


def test_expected_routes_from_the_prd(monkeypatch):
    review, f, fake = run(monkeypatch)
    routes = [x.route for x in review.findings]
    assert (routes.count("ready"), routes.count("escalate"), routes.count("needs_call")) == (2, 3, 4)
    assert {r for r in f if f[r].route == "ready"} == {"auto_renewal", "termination_notice"}
    assert {r for r in f if f[r].route == "escalate"} == {"payment_terms", "indemnification", "data_ownership"}
    assert {role for role, _ in fake.calls} == {"main", "check"}


def test_liability_goes_to_a_person_whatever_the_model_says(monkeypatch):
    for verdict in ("breach", "compliant", "unclear"):
        _, f, _ = run(monkeypatch, items=swap("liability_cap", verdict=verdict))
        assert f["liability_cap"].route == "needs_call"


def test_skipped_rule_is_reported(monkeypatch):
    _, f, _ = run(monkeypatch, items=[i for i in ITEMS if i["rule_id"] != "payment_terms"])
    assert f["payment_terms"].verdict == "missing" and f["payment_terms"].route == "needs_call"


def test_made_up_quote_goes_to_a_person(monkeypatch):
    _, f, _ = run(monkeypatch, items=swap("payment_terms", quote="within 10 days of the invoice"))
    assert f["payment_terms"].route == "needs_call"


def test_wrong_number_goes_to_a_person(monkeypatch):
    _, f, _ = run(monkeypatch, items=swap("payment_terms", contract_value=45, verdict="compliant"))
    assert f["payment_terms"].route == "needs_call"


@pytest.mark.parametrize("edit", ["within 60 days of receipt", "within 30 days of receipt in Delaware", "promptly"])
def test_bad_edit_is_retried_then_goes_to_a_person(monkeypatch, edit):
    _, f, fake = run(monkeypatch, edits={**EDITS, "payment_terms": edit})
    assert f["payment_terms"].route == "needs_call"
    assert [s for _, s in fake.calls].count("submit_edits") == 2


def test_second_model_disagreement_goes_to_a_person(monkeypatch):
    _, f, _ = run(monkeypatch, judge=lambda p: "compliant")
    assert not [x for x in f.values() if x.route in ("ready", "escalate")]


def test_second_model_down_approves_nothing(monkeypatch):
    fake = FakeModels()

    def call(role, messages, tools, model=None):
        if role == "check":
            raise llm.LLMError("groq: 429")
        return fake(role, messages, tools)
    monkeypatch.setattr(llm, "_call", call)
    review = run_review(TEXT, "Customer")
    assert {f.route for f in review.findings} == {"needs_call"} and review.warnings


def test_compliant_clause_has_no_edit(monkeypatch):
    text = TEXT.replace("within 15 days", "within 45 days")
    items = [item("2", "payment_terms", "within 45 days of receipt", "compliant", 45)]
    monkeypatch.setattr(llm, "_call", FakeModels(items=items, other={}, judge=lambda p: "compliant"))
    f = next(x for x in run_review(text, "Customer").findings if x.rule_id == "payment_terms")
    assert f.route == "meets" and not f.replacement


def test_missing_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(llm.LLMError, match="GEMINI_API_KEY is not set"):
        run_review(TEXT, "Customer")


# ---------- whose liability is limited ----------

@pytest.mark.parametrize("verdict", ["breach", "compliant", "unclear"])
def test_reviewer_wrongly_says_both_but_second_model_says_counterparty(monkeypatch, verdict):
    items = swap("liability_cap", limited_party="both", verdict=verdict)
    _, f, _ = run(monkeypatch, items=items, party="counterparty", judge=lambda p: "compliant")
    assert f["liability_cap"].route == "needs_call"
    assert "both sides" in f["liability_cap"].why_route and "only the other side" in f["liability_cap"].why_route


@pytest.mark.parametrize("first,second", [
    ("counterparty", "counterparty"), ("counterparty", "both"), ("zycus", "both"), ("not_applicable", "both")])
def test_rule_must_apply_and_both_models_must_agree(monkeypatch, first, second):
    items = swap("liability_cap", limited_party=first, verdict="compliant")
    _, f, _ = run(monkeypatch, items=items, party=second, judge=lambda p: "compliant")
    assert f["liability_cap"].route == "needs_call"


def test_rule_that_does_not_apply_still_gets_a_draft(monkeypatch):
    _, f, _ = run(monkeypatch, items=swap("liability_cap", limited_party="counterparty", verdict="compliant"))
    assert f["liability_cap"].verdict == "unclear" and f["liability_cap"].replacement == EDITS["liability_cap"]


def test_rule_applies_when_both_models_say_both(monkeypatch):
    items = swap("liability_cap", limited_party="both", verdict="compliant")
    _, f, _ = run(monkeypatch, items=items, party="both", judge=lambda p: "compliant")
    assert f["liability_cap"].route == "meets"


# ---------- terms no rule covers ----------

def test_gap_check_must_answer_for_every_clause(monkeypatch):
    review, _, fake = run(monkeypatch, skip_once="3")
    assert [s for _, s in fake.calls].count("submit_other_terms") == 2
    found = [f for f in review.findings if f.rule_id is None]
    assert [f.clause_id for f in found] == list(OTHER) and {f.route for f in found} == {"needs_call"}


def test_only_terms_no_rule_covers_are_added(monkeypatch):
    covered = "within 15 days of receipt"
    other = {**OTHER, "2": [covered, *OTHER["2"]]}
    review, _, _ = run(monkeypatch, other=other, covered={covered: "payment_terms"})
    assert [f.quote for f in review.findings if f.rule_id is None] == [q for qs in OTHER.values() for q in qs]


# ---------- rules with several parts ----------

def test_edit_must_meet_every_part_of_the_rule(monkeypatch):
    parts = PLAYBOOK["auto_renewal"]["parts"]
    half = "written notice of non-renewal at least 30 days prior to the end of the then-current term"

    def judge(p):
        if p["rule"] == parts[1]:
            return "compliant" if "without penalty" in p["text"] else "breach"
        return "compliant" if any(g in p["text"] for g in [half, *EDITS.values()]) else "breach"
    _, f, fake = run(monkeypatch, edits={**EDITS, "auto_renewal": half}, judge=judge)
    assert f["auto_renewal"].route == "needs_call" and parts[1] in f["auto_renewal"].why_route
    drafts = [p for submit, payload in fake.payloads if submit == "submit_edits" for p in payload
              if p["rule"] == PLAYBOOK["auto_renewal"]["rule"]]
    assert len(drafts) == 2 and drafts[0]["parts"] == parts and parts[1] in " ".join(drafts[1]["problems"])

    _, f, _ = run(monkeypatch, judge=judge)
    assert f["auto_renewal"].route == "ready"
