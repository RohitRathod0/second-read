from pathlib import Path

import pytest

import agents
import checks
import llm
from fakes import EDITS, ITEMS, OTHER, FakeModels, item
from pipeline import run_review
from tools import PLAYBOOK, lookup_playbook, parts_of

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

    def call(role, messages, tools, model=None, effort=None):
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


def test_covered_claim_needs_the_same_words_under_that_rule(monkeypatch):
    damages = OTHER["3"][0]
    # The model says a rule covers it, but the reviewer never quoted these words under that rule.
    review, _, fake = run(monkeypatch, covered={damages: "liability_cap"})
    card = next(f for f in review.findings if f.quote == damages)
    assert card.route == "needs_call" and "Liability cap" in card.why_route
    assert fake.efforts["submit_other_terms"] == "medium" and fake.efforts["submit_review"] is None
    # The right words under another rule do not count either, so the concern joins the finding on those words.
    quote = "within 15 days of receipt"
    review, f, _ = run(monkeypatch, other={"2": [quote[:-8]]}, covered={quote[:-8]: "auto_renewal"})
    assert f["payment_terms"].also and not [x for x in review.findings if x.rule_id is None]


def test_one_term_gives_one_card(monkeypatch):
    interest, damages = OTHER["2"][0], OTHER["3"][0]
    other = {"2": [interest, interest + ".", "accrue interest at 2% per month", "within 15 days of receipt"], "3": [damages]}
    review, _, _ = run(monkeypatch, other=other)
    assert [f.quote for f in review.findings if f.rule_id is None] == [interest + ".", damages]


# ---------- the liability card ----------

def test_card_shows_the_codes_reason_and_compares_the_first_verdict(monkeypatch):
    items = swap("liability_cap", verdict="compliant")
    _, f, _ = run(monkeypatch, items=items, judge=lambda p: "compliant")
    card = f["liability_cap"]
    assert card.route == "needs_call" and card.reason == card.why_route != "liability_cap reason"
    assert next(c for c in card.checks if c.name == "Second model agrees").passed
    _, f, _ = run(monkeypatch, items=items, judge=lambda p: "breach")
    assert next(c for c in f["liability_cap"].checks if c.name == "Second model agrees").note == "It said breach, not compliant"
    assert f["payment_terms"].reason == "payment_terms reason"


# ---------- the end of an edit ----------

@pytest.mark.parametrize("quote,new,want", [
    ("pay in 5 days.", "pay in 30 days", "pay in 30 days."),   # full stop lost
    ("pay in 5 days", "pay in 30 days.", "pay in 30 days"),    # full stop doubled
    ("pay in 5 days.", "pay in 30 days.", "pay in 30 days."),
    ("pay in 5 days", "pay in 30 days", "pay in 30 days"),
    ("pay in 5 days.", "", ""),
])
def test_edit_ends_like_the_contract(quote, new, want):
    assert checks.tidy_end("Buyer shall pay in 5 days. Then rest.", quote, new) == want


def test_lost_full_stop_is_put_back_in_the_review(monkeypatch):
    items = swap("payment_terms", quote="within 15 days of receipt.")
    _, f, _ = run(monkeypatch, items=items)
    assert f["payment_terms"].replacement == EDITS["payment_terms"] + "." and f["payment_terms"].route == "escalate"


# ---------- rules with several parts ----------

def test_edit_must_meet_every_part_of_the_rule(monkeypatch):
    parts = list(parts_of(PLAYBOOK["auto_renewal"]))
    half = "written notice of non-renewal at least 30 days prior to the end of the then-current term"

    def judge(p):
        if p["rule"] == parts[1]:
            return "compliant" if "without penalty" in p["text"] else "breach"
        return "compliant" if any(g in p["text"] for g in [half, *EDITS.values()]) else "breach"
    _, f, fake = run(monkeypatch, edits={**EDITS, "auto_renewal": half}, judge=judge)
    assert f["auto_renewal"].route == "needs_call" and parts[1] in f["auto_renewal"].why_route
    drafts = [p for submit, payload in fake.payloads if submit == "submit_edits" for p in payload
              if p.get("rule") == PLAYBOOK["auto_renewal"]["rule"]]
    assert len(drafts) == 2 and drafts[0]["parts"] == parts and parts[1] in " ".join(drafts[1]["problems"])

    _, f, _ = run(monkeypatch, judge=judge)
    assert f["auto_renewal"].route == "ready"


# ---------- one passage, one card ----------

def test_overlapping_term_joins_the_finding(monkeypatch):
    whole = "Customer shall pay all invoiced amounts within 15 days of receipt."
    review, f, fake = run(monkeypatch, other={"2": [whole]})
    card = f["payment_terms"]
    assert card.quote == whole and card.also == ["no rule covers this"]
    assert not [x for x in review.findings if x.rule_id is None]
    job = next(p for submit, payload in fake.payloads if submit == "submit_edits" for p in payload if p["quote"] == whole)
    assert job["other_concerns"] == card.also
    asked = [p["rule"] for submit, payload in fake.payloads if submit == "submit_verdicts" for p in payload]
    assert any("no rule covers this" in r for r in asked)


def test_edit_that_leaves_the_other_concern_goes_to_a_person(monkeypatch):
    def judge(p):
        if "no rule covers this" in p["rule"]:
            return "breach"
        return "compliant" if any(g in p["text"] for g in EDITS.values()) else "breach"
    _, f, _ = run(monkeypatch, other={"2": ["Customer shall pay all invoiced amounts within 15 days"]}, judge=judge)
    assert f["payment_terms"].route == "needs_call"


def merge(text, findings, terms):
    def make(kind, quote, verdict="breach"):
        return agents.Item(clause_id="1", rule_id=kind, quote=quote, verdict=verdict, reason=f"about {quote}")
    found, texts = [make("payment_terms", *f) for f in findings], {"1": text}
    left = checks.merge_overlaps(found, [make("none", t, "no_rule") for t in terms], texts)
    return [f.quote for f in found], [t.quote for t in left]


@pytest.mark.parametrize("text,findings,terms,want_found,want_left", [
    ("one two three four five six", [("two three",)], ["three four five"], ["two three four five"], []),
    ("one two three four five six", [("two three",)], ["five six"], ["two three"], ["five six"]),
    # Two findings share a long term. Each grows, and neither runs into the other.
    ("one two three four five six", [("two",), ("five",)], ["one two three four five six"], ["one two three four", "five six"], []),
    # A finding that meets its rule gets no edit, so the term is not hidden in it.
    ("one two three four five six", [("two three", "compliant")], ["three four five"], ["two three"], ["three four five"]),
    # An edit cannot cross paragraphs in Word, so the rest keeps its own card.
    ("one two three\nfour five six", [("two three",)], ["two three\nfour five"], ["two three"], ["four five"]),
])
def test_merge_never_overlaps_another_finding(text, findings, terms, want_found, want_left):
    assert merge(text, findings, terms) == (want_found, want_left)


# ---------- how a number reads for the other side ----------

def test_low_cap_is_explained_and_the_reading_is_never_shown_to_a_model(monkeypatch):
    _, f, fake = run(monkeypatch, items=swap("liability_cap", verdict="compliant"), judge=lambda p: "compliant")
    assert f["liability_cap"].route == "needs_call"
    assert f["liability_cap"].reason == (
        "Likely deviation: 3 months is below 12 months. A low cap limits what Zycus can recover. "
        "The playbook only sets a maximum, so a person must confirm.")
    assert "other_side" not in fake.seen and PLAYBOOK["liability_cap"]["other_side"]["note"] not in fake.seen


@pytest.mark.parametrize("value,starts", [(1, "Likely deviation: 1 month is below 12 months."),
                                          (24, "Probably fine: 24 months is not below 12 months."), (None, "Both models say")])
def test_other_side_numbers_come_from_the_finding(value, starts):
    i = agents.Item(clause_id="1", rule_id="liability_cap", quote=f"fees of {value} months", verdict="unclear", reason="",
                    contract_value=value, limited_party="counterparty")
    assert checks.not_for_this_case(i, PLAYBOOK["liability_cap"], "counterparty").startswith(starts)


# ---------- suggestions and severity ----------

def test_uncovered_terms_get_a_suggestion_with_blanks(monkeypatch):
    review, _, _ = run(monkeypatch)
    cards = [f for f in review.findings if f.rule_id is None]
    assert [f.replacement for f in cards] == ["Suggested wording with [NUMBER]"] * 2
    assert {f.route for f in cards} == {"needs_call"}


@pytest.mark.parametrize("rate", ["0.5", "1"])  # 1 is in the contract, but only as a clause number
def test_invented_number_becomes_a_blank(monkeypatch, rate):
    review, _, fake = run(monkeypatch, suggest=f"interest at {rate}% per month")
    cards = [f for f in review.findings if f.rule_id is None]
    assert {f.replacement for f in cards} == {"interest at [NUMBER]% per month"} and {f.route for f in cards} == {"needs_call"}
    assert [s for _, s in fake.calls].count("submit_edits") == 1


@pytest.mark.parametrize("quote,new,want", [
    ("at 2% per month", "at 2% per month after 10 days", "at 2% per month after [NUMBER] days"),
    ("at 2% per month", "at one percent (1%) per month", "at [NUMBER] percent ([NUMBER]%) per month"),
    ("within ten days", "within thirty (30) days", "within [NUMBER] days"),
    ("within thirty (30) days", "within thirty (30) days of notice", "within thirty (30) days of notice"),
    ("at 2%", "up to 1,000.50 in total", "up to [NUMBER] in total"),
    ("at 2%", "within [45 days] of notice", "within [NUMBER days] of notice"),
    ("at 2%", "by one party to the other", "by one party to the other"),
])
def test_blank_numbers(quote, new, want):
    assert checks.blank_numbers(quote, new) == want


def test_suggestion_that_invents_a_name_is_dropped(monkeypatch):
    review, _, fake = run(monkeypatch, suggest="interest set by the Reserve Bank")
    assert {f.replacement for f in review.findings if f.rule_id is None} == {""}
    assert [s for _, s in fake.calls].count("submit_edits") == 2


def test_severity_is_set_by_code(monkeypatch):
    review, f, _ = run(monkeypatch, items=[i for i in ITEMS if i["rule_id"] != "governing_law"])
    assert f["auto_renewal"].severity == "Minor, negotiable" and f["payment_terms"].severity == "Serious"
    assert f["governing_law"].verdict == "missing" and f["governing_law"].severity == "Serious"
    assert {x.severity for x in review.findings if x.rule_id is None} == {"Not rated by the playbook"}


# ---------- a required point must at least be mentioned ----------

def test_edit_that_never_mentions_a_required_point_fails_even_if_the_second_model_passes_it(monkeypatch):
    half = "written notice of non-renewal at least 30 days prior to the end of the then-current term"

    def judge(p):
        return "compliant" if any(g in p["text"] for g in [half, *EDITS.values()]) else "breach"
    _, f, fake = run(monkeypatch, edits={**EDITS, "auto_renewal": half}, judge=judge)
    assert f["auto_renewal"].route == "needs_call" and "never mentions penalty or penalties" in f["auto_renewal"].why_route
    drafts = [p for submit, payload in fake.payloads if submit == "submit_edits" for p in payload
              if p.get("rule") == PLAYBOOK["auto_renewal"]["rule"]]
    assert len(drafts) == 2 and "never mentions penalty" in " ".join(drafts[1]["problems"])


@pytest.mark.parametrize("clause,ok", [("Renews. Either party may cancel without PENALTY.", True), ("No penalties apply.", True),
                                       ("Renews unless notice is given.", False), ("The penaltyless term renews.", False)])
def test_word_check_reads_the_whole_edited_clause(clause, ok):
    i = agents.Item(clause_id="1", rule_id="auto_renewal", quote="10 days", verdict="breach", reason="", contract_value=10)
    found = checks.draft_problems(i, "30 days", PLAYBOOK["auto_renewal"], clause, clause)
    assert bool(found) != ok


def test_second_model_is_told_that_silence_is_a_breach(monkeypatch):
    _, _, fake = run(monkeypatch)
    assert "silent on a point the rule requires" in fake.seen
    assert lookup_playbook(["auto_renewal"])["auto_renewal"]["parts"] == list(parts_of(PLAYBOOK["auto_renewal"]))
    assert "mentions" not in fake.seen
