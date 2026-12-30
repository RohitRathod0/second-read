"""Read a contract, split it into clauses, and write Word tracked changes."""
import io
import re
import unicodedata
from copy import deepcopy
from datetime import datetime, timezone

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from pydantic import BaseModel
from pypdf import PdfReader
from pypdf.errors import PyPdfError

MAX_CHARS = 40_000
MAX_PAGES = 50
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


PACK_START = re.compile(r"\d+\. Sample counterparty-proposed contract")
PACK_END = re.compile(r"\d+\. What your agent should catch")


def _contract_only(texts):
    """Which paragraphs to read: all of them, or only the contract if this is Zycus's assignment pack.
    The pack also holds the answer key, which the agent must never see. Returns (start, end)."""
    start = next((i for i, t in enumerate(texts) if PACK_START.match(t)), None)
    end = next((i for i, t in enumerate(texts) if PACK_END.match(t)), len(texts))
    if start is None:
        return 0, end
    # Skip the intro line too. It tells the reader that several clauses break the playbook.
    # The title comes before the first numbered clause, so a stray line in capitals can never cut clauses off.
    first = next((i for i in range(start + 1, end) if re.match(r"\d+\.\s", texts[i])), end)
    return next((i for i in range(start + 1, first) if texts[i].isupper()), start + 1), end


def _contract_paragraphs(doc):
    start, end = _contract_only([_ptext(p).strip() for p in doc.paragraphs])
    return doc.paragraphs[start:end]


def open_docx(data):
    doc = Document(io.BytesIO(data))
    body = doc.element.body
    if next(body.iter(qn("w:ins"), qn("w:del")), None) is not None:
        raise ValueError("This file already has tracked changes. Accept or reject them in Word first.")
    text = "\n".join(t for p in _contract_paragraphs(doc) if (t := _ptext(p).strip()))
    if not text:
        raise ValueError("No readable text found. Scanned documents are not supported.")
    return doc, text


NUMBERED = re.compile(r"""(\d{1,3})\.\s+["'(\u201c\u2018]?[A-Z]""")
# Page numbers, and the date and address that browsers print on each page.
MARGIN = re.compile(r"(page\s*)?\d+(\s*(of|/)\s*\d+)?|(https?|file)://\S+(\s+\d+/\d+)?"
                    r"|\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4},?\s+\d{1,2}:\d{2}(\s*[ap]m)?", re.I)


def _drop_margins(pages):
    """Remove page numbers, and headers or footers that repeat on most pages."""
    def key(line):
        return re.sub(r"\d+", "#", line)
    edges = [key(line) for p in pages for line in {*p[:3], *p[-3:]}] if len(pages) > 1 else []
    repeated = {k for k in edges if edges.count(k) > len(pages) / 2}
    out = []
    for p in pages:
        while p and (MARGIN.fullmatch(p[0]) or key(p[0]) in repeated):
            p = p[1:]
        while p and (MARGIN.fullmatch(p[-1]) or key(p[-1]) in repeated):
            p = p[:-1]
        out.append(p)
    return out


def _join_lines(lines):
    """Turn a PDF's wrapped lines back into paragraphs, one for each numbered clause."""
    numbered = any(NUMBERED.match(l) for l in lines)
    words, width = set(re.findall(r"\w+", " ".join(lines).lower())), max(map(len, lines))

    def is_title(n):
        near = lines[max(n - 1, 0):n] + lines[n + 1:n + 2]
        return (lines[n].isupper() and re.search(r"[A-Z]{3}", lines[n]) and " " in lines[n] and len(lines[n]) <= 70 and lines[n][-1] not in ".,;:"
                and not any(l.isupper() for l in near))
    out, last = [], 0
    for n, line in enumerate(lines):
        prev, m = lines[n - 1] if n else "", NUMBERED.match(line)
        ended = not prev or prev[-1] in ".!?:;"
        two = f"{line} {lines[n + 1]}" if n + 1 < len(lines) else line
        clause = bool(m) and (ended or int(m[1]) in (1, last + 1))
        pack = bool(PACK_START.match(two) or PACK_END.match(two))
        if (not out or clause or pack or is_title(n) or is_title(n - 1)
                or (not numbered and ended and len(prev) < 0.8 * width)):
            out.append(line)
            last = int(m[1]) if m else last
        elif prev.endswith("-") and line[0].islower():
            left, right = re.search(r"\w*(?=-$)", prev)[0], re.match(r"\w+", line)[0]
            split_word = (left + right).lower() in words  # "agree-" + "ment" is one word, "non-" + "renewal" is not
            out[-1] = (out[-1][:-1] if split_word else out[-1]) + line
        else:
            out[-1] += " " + line
    return out


def open_pdf(data):
    """Returns (contract text, numbers of the pages that had no readable text)."""
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ValueError("This PDF is encrypted. Save a copy without a password and upload that.")
        if len(reader.pages) > MAX_PAGES:
            raise ValueError(f"This PDF has more than {MAX_PAGES} pages.")
        raw = [unicodedata.normalize("NFKC", p.extract_text() or "").replace("\u00ad", "") for p in reader.pages]
    except PyPdfError:
        raise ValueError("This PDF could not be read.") from None
    pages = [[" ".join(l.split()) for l in t.splitlines() if l.strip()] for t in raw]
    empty = [n for n, p in enumerate(pages, 1) if not p]
    lines = [l for p in _drop_margins([p for p in pages if p]) for l in p]
    if not re.search(r"[A-Za-z]{2}", " ".join(lines)):
        raise ValueError("No readable text found. Scanned documents are not supported.")
    texts = _join_lines(lines)
    start, end = _contract_only(texts)
    return "\n".join(texts[start:end]), empty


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
