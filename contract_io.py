"""Read a contract, split it into clauses, and write Word tracked changes."""
import io
import re
from copy import deepcopy
from datetime import datetime, timezone

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from pydantic import BaseModel

MAX_CHARS = 40_000
_SAME = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                       "\u00a0": " ", "\u2011": "-", "\u2013": "-", "\n": " ", "\t": " "})


class Clause(BaseModel):
    id: str
    title: str
    text: str


def _plain(s):
    return s.translate(_SAME).lower()


def locate(text, quote):
    """Find quote in text, ignoring case and curly quotes. Returns (start, end) or None."""
    q = _plain(quote).strip()
    if not q:
        return None
    i = _plain(text).find(q)
    return (i, i + len(q)) if i >= 0 else None


def _ptext(p):
    return "".join(r.text for r in p.runs)


def _contract_paragraphs(doc):
    """All paragraphs, or only the contract if this is Zycus's assignment pack.
    The pack also holds the answer key, which the agent must never see."""
    ps = doc.paragraphs
    texts = [_ptext(p).strip() for p in ps]
    start = next((i for i, t in enumerate(texts) if re.match(r"\d+\. Sample counterparty-proposed contract", t)), None)
    end = next((i for i, t in enumerate(texts) if re.match(r"\d+\. What your agent should catch", t)), None)
    if start is None or end is None:
        return ps
    # Skip the intro line too. It tells the reader that several clauses break the playbook.
    title = next((i for i in range(start + 1, end) if texts[i].isupper()), start + 1)
    return ps[title:end]


def open_docx(data):
    doc = Document(io.BytesIO(data))
    body = doc.element.body
    if next(body.iter(qn("w:ins"), qn("w:del")), None) is not None:
        raise ValueError("This file already has tracked changes. Accept or reject them in Word first.")
    text = "\n".join(t for p in _contract_paragraphs(doc) if (t := _ptext(p).strip()))
    if not text:
        raise ValueError("No readable text found. Scanned documents are not supported.")
    return doc, text


def text_to_docx(text):
    doc = Document()
    for line in text.splitlines():
        if line.strip():
            doc.add_paragraph(line.strip())
    return doc


def split_clauses(text):
    if len(text) > MAX_CHARS:
        raise ValueError(f"This contract is longer than {MAX_CHARS:,} characters.")
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not any(re.match(r"\d+\.\s", l) for l in lines):
        return [Clause(id=f"P{i}", title=f"Paragraph {i}", text=l) for i, l in enumerate(lines, 1)]
    clauses, seen = [], {}
    for line in lines:
        m = re.match(r"(\d+)\.\s+(.*)", line)
        if m:
            n = m[1]
            seen[n] = seen.get(n, 0) + 1
            cid = n if seen[n] == 1 else f"{n}-{seen[n]}"
            clauses.append(Clause(id=cid, title=m[2].split(".")[0][:60], text=line))
        elif clauses:
            clauses[-1].text += "\n" + line
        else:
            clauses.append(Clause(id="0", title="Opening", text=line))
    return clauses


def _split_run(p, pos):
    """Make sure a run boundary exists at character pos."""
    at = 0
    for r in p.runs:
        n = len(r.text)
        if at < pos < at + n:
            right = deepcopy(r._r)
            r._r.addnext(right)
            text, cut = r.text, pos - at
            r.text = text[:cut]
            next(x for x in p.runs if x._r is right).text = text[cut:]
            return
        at += n


def _mark(tag, n, when):
    e = OxmlElement(tag)
    e.set(qn("w:id"), str(n))
    e.set(qn("w:author"), "Second Read")
    e.set(qn("w:date"), when)
    return e


def _track(p, start, end, new, n, when):
    _split_run(p, start)
    _split_run(p, end)
    at, hit = 0, []
    for r in p.runs:
        if start <= at < end and r.text:
            hit.append(r)
        at += len(r.text)
    added = deepcopy(hit[0]._r)
    deleted = _mark("w:del", n, when)
    hit[0]._r.addprevious(deleted)
    for r in hit:
        deleted.append(r._r)
        for t in r._r.findall(qn("w:t")):
            t.tag = qn("w:delText")
            t.set(qn("xml:space"), "preserve")
    inserted = _mark("w:ins", n + 1, when)
    inserted.append(added)
    deleted.addnext(inserted)
    # Set the text last: python-docx rebuilds the run content here.
    from docx.text.run import Run
    Run(added, p).text = new


def export_redlines(doc, edits):
    """edits: list of (clause_text, quote, replacement). Returns (bytes, edits not applied)."""
    out = io.BytesIO()
    doc.save(out)
    doc = Document(io.BytesIO(out.getvalue()))
    when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    missed = []
    for i, (clause_text, quote, new) in enumerate(edits):
        lines = {l.strip() for l in clause_text.splitlines()}
        for p in _contract_paragraphs(doc):
            t = _ptext(p)
            # A paragraph edited earlier has lost some text, so match by its remaining quote.
            same = t.strip() in lines or p._p.find(qn("w:del")) is not None
            span = locate(t, quote) if same else None
            if span:
                _track(p, *span, new, 9000 + 2 * i, when)
                break
        else:
            missed.append(quote)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue(), missed
