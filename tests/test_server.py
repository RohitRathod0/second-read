import io
import json
import shutil
from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn
from fastapi.testclient import TestClient
from pypdf import PdfWriter

import contract_io as cio
import llm
import server
from fakes import EDITS, FakeModels
from pdfs import make_pdf, wrap

ROOT = Path(__file__).parent.parent
TEXT = (ROOT / "samples" / "northwind.txt").read_text(encoding="utf-8")


@pytest.fixture
def web(monkeypatch):
    monkeypatch.setattr(server, "usage", {"day": None, "used": 0})
    return TestClient(server.app)


@pytest.fixture
def fake(monkeypatch):
    f = FakeModels()
    monkeypatch.setattr(llm, "_call", f)
    return f


def docx(text=TEXT, table=False):
    doc, out = cio.text_to_docx(text), io.BytesIO()
    if table:
        doc.add_table(1, 1)
    doc.save(out)
    return {"file": ("c.docx", out.getvalue())}


def review(web, files=None, **data):
    r = web.post("/api/review", data={"role": "Customer", **data}, files=files)
    return r, [json.loads(line) for line in r.text.splitlines() if line.strip()] if r.status_code == 200 else []


def edit(id, clause, quote, new):
    return {"id": id, "clause_id": clause, "quote": quote, "replacement": new}


PAY = edit("F3", "2", "within 15 days of receipt", "within 30 days of receipt")
NOTICE = edit("F2", "1", "7 days' written notice", "30 days' written notice")


def export(web, edits, files=None, **data):
    return web.post("/api/export", data={"edits": json.dumps(edits), **({} if files or data else {"text": TEXT}), **data}, files=files)


def test_pages_and_samples(web):
    assert web.get("/").status_code == 200 and web.get("/static/app.js").status_code == 200
    assert web.get("/health").json() == {"status": "ok"}
    body = web.get("/api/samples").json()
    assert [s["id"] for s in body["samples"]] == ["northwind", "compliant", "vague"]
    assert body["samples"][0]["text"] == TEXT and body["samples"][0]["review"]["role"] == "Customer"
    assert "liability_cap" in body["rules"]


@pytest.mark.parametrize("source", ["sample", "text", "file"])
def test_review_streams_steps_then_the_result(web, fake, source):
    kw = {"sample": {"sample": "northwind"}, "text": {"text": TEXT}, "file": {"files": docx(table=True)}}[source]
    r, lines = review(web, **kw)
    assert r.headers["content-type"].startswith("application/x-ndjson")
    assert {line["type"] for line in lines[:-1]} == {"step"} and {"Reviewer", "Gap check", "Drafter", "Second opinion"} == {
        line["agent"] for line in lines[:-1]}
    assert [line["agent"] for line in lines[:-1] if line["done"]] == ["Reviewer", "Gap check", "Drafter", "Second opinion"]
    routes = [f["route"] for f in lines[-1]["review"]["findings"]]
    assert [routes.count(x) for x in ("ready", "escalate", "needs_call")] == [2, 3, 4]
    assert bool(lines[-1]["notices"]) == (source == "file")


@pytest.mark.parametrize("kw,words", [
    ({}, "Add a contract"), ({"text": "  "}, "Add a contract"), ({"sample": "../.env"}, "Unknown sample"),
    ({"text": TEXT, "role": "Judge"}, "Customer or the Vendor"), ({"text": "a" * 40_001}, "longer than"),
    ({"files": {"file": ("c.docx", b"not a word file")}}, "could not be read"),
    ({"files": {"file": ("c.docx", b"0" * (2 * 1024 * 1024 + 1))}}, "larger than 2 MB"),
])
def test_bad_requests_are_refused_without_using_a_review(web, fake, kw, words):
    r, _ = review(web, **kw)
    assert r.status_code in (400, 413) and words in r.json()["error"]
    assert not fake.calls and server.usage["used"] == 0


def test_daily_limit(web, fake, monkeypatch):
    monkeypatch.setattr(server, "DAILY_LIMIT", 1)
    assert review(web, text=TEXT)[0].status_code == 200
    fake.calls.clear()
    r, _ = review(web, text=TEXT)
    assert r.status_code == 429 and "limit of 1" in r.json()["error"] and not fake.calls


@pytest.mark.parametrize("error", [llm.LLMError("gemini: 429 SECRET detail"), KeyError("SECRET")])
def test_errors_are_short_and_logged(web, monkeypatch, caplog, error):
    def call(*_):
        raise error
    monkeypatch.setattr(llm, "_call", call)
    r, lines = review(web, text=TEXT)
    assert [line["type"] for line in lines] == ["error"] and "SECRET" not in r.text and "SECRET" in caplog.text


def test_second_model_error_is_a_short_warning(web, monkeypatch, caplog):
    fake = FakeModels()

    def call(role, *a, **kw):
        if role == "check":
            raise llm.LLMError("groq: 429 SECRET detail")
        return fake(role, *a, **kw)
    monkeypatch.setattr(llm, "_call", call)
    r, lines = review(web, text=TEXT)
    assert lines[-1]["review"]["warnings"] and "SECRET" not in r.text and "SECRET" in caplog.text


@pytest.mark.parametrize("files", [None, "docx"])
def test_export_returns_tracked_changes(web, files):
    r = export(web, [PAY, NOTICE], files=docx() if files else None)
    assert r.status_code == 200 and r.headers["x-not-placed"] == ""
    body = Document(io.BytesIO(r.content)).element.body
    inserted = ["".join(t.text for t in e.iter(qn("w:t"))) for e in body.iter(qn("w:ins"))]
    assert inserted == [NOTICE["replacement"], PAY["replacement"]]
    assert len(list(body.iter(qn("w:del")))) == 2


def test_export_reports_edits_it_could_not_place(web):
    r = export(web, [PAY, edit("F9", "2", "words that are not there", "new")])
    assert r.status_code == 200 and r.headers["x-not-placed"] == "F9"
    assert export(web, [edit("F9", "2", "words that are not there", "new")]).status_code == 422


@pytest.mark.parametrize("edits,words", [
    ([], "at least one"), ([{**PAY, "replacement": " "}], "no wording"),
    ([edit("F7", "6", "the jurisdiction in which Vendor's headquarters is located", EDITS["governing_law"])], "[brackets]"),
    ([PAY, edit("F8", "2", "15 days of receipt. Late payments", "other")], "same words"),
    ([{**PAY, "replacement": "bad \x00 character"}], "Word cannot store"), ([{"id": "F1"}], "could not be read"),
])
def test_export_refuses_bad_edits(web, edits, words):
    r = export(web, edits)
    assert r.status_code == 400 and words in r.json()["error"]


def test_page_starts_with_a_choice_and_never_offers_the_vendor_role(web):
    page = web.get("/").text
    for words in ("Try the sample contract", "Upload Word or PDF", "Paste text", "Review this contract", "Zycus is the customer in this contract"):
        assert words in page
    assert "<select" not in page and "Vendor" not in page
    script = web.get("/static/app.js").text
    assert 'form.set("role", "Customer")' in script and "innerHTML" not in script


def test_saved_runs_from_before_new_fields_still_load(web, monkeypatch, tmp_path):
    for folder in ("samples", "saved_runs"):
        shutil.copytree(ROOT / folder, tmp_path / folder)
    old = json.loads((ROOT / "docs" / "first_run.json").read_text(encoding="utf-8"))
    assert "severity" not in old["findings"][0] and "also" not in old["findings"][0]
    (tmp_path / "saved_runs" / "northwind.json").write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(server, "HERE", tmp_path)
    found = web.get("/api/samples").json()["samples"][0]["review"]["findings"]
    assert {f["severity"] for f in found} == {"Minor, negotiable", "Serious"}


# ---------- PDF and the assignment pack ----------

CONTRACT = [p for p in TEXT.splitlines() if p.strip()]
SECRET = "ANSWERKEY"
PACK = ["ASSIGNMENT PACK", "1. About this track. Read the pack first.", "2. Zycus standard contract playbook",
        f"Liability cap must not exceed twelve months. {SECRET}", "3. Sample counterparty-proposed contract (deviates from the playbook)",
        f"The draft below has several clauses that deviate, and the agent must catch them. {SECRET}", *CONTRACT,
        "4. What your agent should catch (for reference)", f"Clause 1 has a short notice period. {SECRET}", f"5. Marking. {SECRET}"]


def pdf(pages):
    return {"file": ("c.pdf", make_pdf(pages))}


@pytest.mark.parametrize("width", [60, 78, 100])
def test_pdf_lines_become_one_paragraph_for_each_clause(width):
    text, empty = cio.open_pdf(make_pdf(wrap(CONTRACT, width)))
    assert text.splitlines() == CONTRACT and not empty


@pytest.mark.parametrize("per_page", [100, 22])
def test_browser_print_headers_do_not_cut_or_join_the_contract(per_page):
    pages = [p[1:-1] + ["12/30/26, 3:25 PM", f"https://example.com/pack.html {n}/9"] for n, p in enumerate(wrap(PACK, 70, per_page), 1)]
    assert cio.open_pdf(make_pdf(pages))[0].splitlines() == CONTRACT


def test_stray_capitals_after_the_first_clause_never_cut_clauses_off():
    text = cio.open_docx(docx("\n".join([*PACK[:7], *CONTRACT[1:4], "3:25 PM", *CONTRACT[4:], *PACK[-3:]]))["file"][1])[1]
    assert all(c in text for c in CONTRACT[1:]) and SECRET not in text


def test_pdf_words_split_over_lines():
    lines = ["1. Renewal. The parties agree-", "ment is subject to non-", "renewal. This agreement ends within", "30. June is the end date.", "2. Pay."]
    assert cio.open_pdf(make_pdf([lines]))[0].splitlines() == [
        "1. Renewal. The parties agreement is subject to non-renewal. This agreement ends within 30. June is the end date.", "2. Pay."]


@pytest.mark.parametrize("kind", ["pdf", "docx"])
def test_answer_section_never_reaches_a_model(web, fake, kind):
    files = pdf(wrap(PACK)) if kind == "pdf" else docx("\n".join(PACK))
    _, lines = review(web, files=files)
    assert lines[-1]["type"] == "result" and lines[-1]["text"].splitlines() == CONTRACT
    assert SECRET not in fake.seen and "What your agent" not in fake.seen and "deviate" not in fake.seen
    assert SECRET not in json.dumps(lines)
    assert any("new Word file" in n for n in lines[-1]["notices"]) == (kind == "pdf")


def test_pdf_export_is_a_new_word_file_with_tracked_changes(web, fake):
    files = pdf(wrap(PACK))
    found = review(web, files=files)[1][-1]["review"]["findings"]
    edits = [edit(f["id"], f["clause_id"], f["quote"], f["replacement"]) for f in found if f["route"] in ("ready", "escalate")]
    r = export(web, edits, files=files)
    assert r.status_code == 200 and r.headers["x-not-placed"] == ""
    doc = Document(io.BytesIO(r.content))
    assert len(list(doc.element.body.iter(qn("w:ins")))) == len(edits) == 5
    assert SECRET not in "".join(t.text or "" for t in doc.element.body.iter(qn("w:t"), qn("w:delText")))


def blank_pdf(pages, password=None):
    w, out = PdfWriter(), io.BytesIO()
    for _ in range(pages):
        w.add_blank_page(595, 842)
    if password:
        w.encrypt(password, algorithm="RC4-128")
    w.write(out)
    return out.getvalue()


@pytest.mark.parametrize("data,words", [
    (blank_pdf(2), "Scanned documents"), (blank_pdf(1, "x"), "encrypted"), (blank_pdf(51), "more than 50 pages"),
    (b"%PDF-1.4 rubbish", "could not be read"),
])
def test_pdfs_that_cannot_be_reviewed(web, fake, data, words):
    r, _ = review(web, files={"file": ("c.pdf", data)})
    assert r.status_code == 400 and words in r.json()["error"] and not fake.calls


def test_page_without_text_is_reported(web, fake):
    pages = wrap(CONTRACT)
    _, lines = review(web, files=pdf([pages[0], [], *pages[1:]]))
    assert any("page 2" in n for n in lines[-1]["notices"])
