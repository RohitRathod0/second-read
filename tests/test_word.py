import io
from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn

import contract_io as cio
from fakes import EDITS, ITEMS

TEXT = (Path(__file__).parent.parent / "samples" / "northwind.txt").read_text(encoding="utf-8")


def read(data, drop):
    """Text of the document with one kind of tracked change removed."""
    doc = Document(io.BytesIO(data))
    for e in list(doc.element.body.iter(qn(drop))):
        e.getparent().remove(e)
    return ["".join(t.text or "" for t in p._p.iter(qn("w:t"), qn("w:delText"))) for p in doc.paragraphs]


def test_split():
    assert [c.id for c in cio.split_clauses(TEXT)] == ["0", *"12345678"]


def test_export_keeps_the_original_and_adds_every_edit():
    clauses = {c.id: c.text for c in cio.split_clauses(TEXT)}
    edits = [(clauses[i["clause_id"]], i["quote"], EDITS[i["rule_id"]]) for i in ITEMS if i["rule_id"] != "none"]
    data, missed = cio.export_redlines(cio.text_to_docx(TEXT), edits)
    assert not missed
    assert read(data, "w:ins") == [l.strip() for l in TEXT.splitlines() if l.strip()]  # reject all
    accepted = "\n".join(read(data, "w:del"))  # accept all
    assert all(new in accepted for *_, new in edits)


def test_export_across_formatted_runs():
    doc = Document()
    p = doc.add_paragraph("2. Pay within ")
    p.add_run("15").bold = True
    p.add_run(" days of receipt.")
    data, missed = cio.export_redlines(doc, [("2. Pay within 15 days of receipt.", "within 15 days", "within 30 days")])
    assert not missed
    assert read(data, "w:del") == ["2. Pay within 30 days of receipt."]
    assert read(data, "w:ins") == ["2. Pay within 15 days of receipt."]


def test_answer_key_never_reaches_the_agent():
    doc = Document()
    for t in ["2. Zycus standard contract playbook", "3. Sample counterparty-proposed contract",
              "Several clauses deviate from the playbook.", "VENDOR AGREEMENT", "1. Term. Ten days.", "4. What your agent should catch (for reference)", "Clause 1 is bad"]:
        doc.add_paragraph(t)
    out = io.BytesIO()
    doc.save(out)
    assert cio.open_docx(out.getvalue())[1] == "VENDOR AGREEMENT\n1. Term. Ten days."


def test_file_with_tracked_changes_is_refused():
    data, _ = cio.export_redlines(cio.text_to_docx("1. Pay in 15 days."), [("1. Pay in 15 days.", "15", "30")])
    with pytest.raises(ValueError, match="tracked changes"):
        cio.open_docx(data)
