import io
import json
from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn
from fastapi.testclient import TestClient

import contract_io as cio
import llm
import server
from fakes import EDITS, FakeModels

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
