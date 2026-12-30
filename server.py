"""Second Read on the web. Decisions are made in pipeline.py and checks.py; this file only serves them."""
import io
import json
import logging
import queue
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from docx import Document
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, TypeAdapter, ValidationError
from starlette.formparsers import MultiPartParser

import checks
import contract_io as cio
import llm
from pipeline import run_review
from tools import PLAYBOOK

log = logging.getLogger("second_read")
HERE = Path(__file__).resolve().parent
SAMPLES = {"northwind": "Northwind (the assignment sample)", "compliant": "Fully compliant version",
           "vague": "Vague wording version"}
ROLES = ("Customer", "Vendor")
DAILY_LIMIT = 20  # live reviews per day, all visitors of this server process together
MAX_FILE = 2 * 1024 * 1024
MAX_BODY = 3 * 1024 * 1024
MAX_UNZIPPED = 40 * 1024 * 1024
WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
STEPS = {"lookup_playbook": "looked up the playbook", "compare_to_limit": "checked a number against a rule",
         "submit_review": "submitted its review", "submit_other_terms": "went through every clause for terms no rule covers",
         "submit_edits": "submitted its edits", "submit_verdicts": "submitted its verdicts"}
BUSY = "The AI service is not available right now. Please try again in a few minutes."

MultiPartParser.spool_max_size = MAX_BODY  # keep uploads in memory, never in a temp file

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


class Problem(Exception):
    """An error whose text is safe and useful to show to a visitor."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


@app.exception_handler(Problem)
def show_problem(_, e):
    return JSONResponse({"error": e.message}, e.status)


# ---------- daily limit ----------

usage = {"day": None, "used": 0}
usage_lock = threading.Lock()


def take_slot():
    """Count one live review. False if today's limit is used up."""
    today = datetime.now(timezone.utc).date()
    with usage_lock:
        if usage["day"] != today:
            usage["day"], usage["used"] = today, 0
        if usage["used"] >= DAILY_LIMIT:
            return False
        usage["used"] += 1
        return True


# ---------- reading a request ----------

def read_docx(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            too_big = sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED
        if not too_big:
            Document(io.BytesIO(data))
    except Exception:
        log.info("Unreadable upload", exc_info=True)
        raise Problem("This file could not be read. Please upload a .docx or .pdf file.") from None
    if too_big:
        raise Problem("This file is too large once opened.", 413)
    try:
        doc, text = cio.open_docx(data)
    except ValueError as e:  # contract_io writes these messages for people
        raise Problem(str(e)) from None
    return doc, text, ["Text inside tables was not reviewed."] if doc.tables else []


def read_pdf(data):
    try:
        text, empty = cio.open_pdf(data)
    except ValueError as e:
        raise Problem(str(e)) from None
    except Exception:  # pypdf can fail in many ways on a damaged file
        log.info("Unreadable PDF", exc_info=True)
        raise Problem("This PDF could not be read.") from None
    notices = ["This came from a PDF, so the download is a new Word file with tracked changes. It does not keep the PDF's layout."]
    if empty:
        notices.append(f"No readable text on page {', '.join(map(str, empty))}, so it was not reviewed.")
    return None, text, notices


def read_upload(data):
    """Returns (doc or None, contract text, notices for the visitor)."""
    if len(data) > MAX_FILE:
        raise Problem("This file is larger than 2 MB.", 413)
    return read_pdf(data) if b"%PDF-" in data[:1024] else read_docx(data)


async def read_form(request):
    """Returns (form, doc or None, contract text, notices)."""
    size = request.headers.get("content-length", "")
    if size.isdigit() and int(size) > MAX_BODY:
        raise Problem("This file is larger than 2 MB.", 413)
    form = await request.form()
    upload, sample = form.get("file"), form.get("sample")
    if hasattr(upload, "read"):
        return form, *await run_in_threadpool(read_upload, await upload.read())
    if sample:
        if sample not in SAMPLES:
            raise Problem("Unknown sample.")
        return form, None, sample_text(sample), []
    text = form.get("text")
    if not isinstance(text, str) or not text.strip():
        raise Problem("Add a contract first.")
    return form, None, text, []


def split(text):
    try:
        return cio.split_clauses(text)
    except ValueError as e:
        raise Problem(str(e)) from None


def sample_text(name):
    return (HERE / "samples" / f"{name}.txt").read_text(encoding="utf-8")


# ---------- pages ----------

@app.get("/")
def home():
    return FileResponse(HERE / "web" / "index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/samples")
def samples():
    out = []
    for name, title in SAMPLES.items():
        saved = HERE / "saved_runs" / f"{name}.json"
        review = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else None
        for f in review["findings"] if review else []:  # runs saved before severity existed
            f.setdefault("severity", checks.severity(PLAYBOOK.get(f["rule_id"])))
        out.append({"id": name, "name": title, "text": sample_text(name), "review": review})
    return {"samples": out, "rules": {rid: r["rule"] for rid, r in PLAYBOOK.items()}}


# ---------- review ----------

def stream(text, role, notices):
    """Run the review in a thread and yield one JSON line per event."""
    lines = queue.Queue()

    def on_event(agent, name, output):
        failed = isinstance(output, dict) and output.get("error")
        lines.put({"type": "step", "agent": agent, "done": name.startswith("submit_") and not failed,
                   "text": "was asked to correct its answer" if failed else STEPS.get(name, "took a step")})

    def work():
        try:
            review = run_review(text, role, on_event)
            lines.put({"type": "result", "review": review.model_dump(), "text": text, "notices": notices})
        except llm.LLMError:
            log.exception("Live review failed")
            lines.put({"type": "error", "message": BUSY})
        except Exception:
            log.exception("Live review crashed")
            lines.put({"type": "error", "message": "The review stopped because of a problem on our side. Please try again."})
        lines.put(None)

    threading.Thread(target=work, daemon=True).start()
    while True:
        try:
            line = lines.get(timeout=10)
        except queue.Empty:
            yield "\n"  # keeps the connection open while a model is thinking
            continue
        if line is None:
            return
        yield json.dumps(line, ensure_ascii=False) + "\n"


@app.post("/api/review")
async def review(request: Request):
    form, _, text, notices = await read_form(request)
    role = form.get("role")
    if role not in ROLES:
        raise Problem("Say whether Zycus is the Customer or the Vendor.")
    split(text)  # refuse a contract that is too long before it uses up a review
    if not take_slot():
        raise Problem(f"Today's limit of {DAILY_LIMIT} live reviews has been reached. Please try again tomorrow. "
                      "The saved runs still work.", 429)
    return StreamingResponse(stream(text, role, notices), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ---------- export ----------

class Edit(BaseModel):
    id: str
    clause_id: str
    quote: str
    replacement: str


def check_edits(edits, clauses):
    """The same rules the page applies, so a request cannot skip them."""
    if not edits:
        raise Problem("Accept at least one edit first.")
    taken = []
    for e in edits:
        if not e.replacement.strip():
            raise Problem("An accepted edit has no wording.")
        if "[" in e.replacement:
            raise Problem("Fill in the blank in [brackets] first.")
        span = cio.locate(clauses.get(e.clause_id, ""), e.quote)
        if span and any(c == e.clause_id and span[0] < end and start < span[1] for c, start, end in taken):
            raise Problem("Two accepted edits change the same words. Keep only one of them.")
        if span:
            taken.append((e.clause_id, *span))


@app.post("/api/export")
async def export(request: Request):
    """The Word file. The ids of edits that could not be placed are in the X-Not-Placed header."""
    form, doc, text, _ = await read_form(request)
    try:
        edits = TypeAdapter(list[Edit]).validate_json(form.get("edits") or "[]")
    except ValidationError:
        raise Problem("The edits could not be read.") from None
    clauses = {c.id: c.text for c in split(text)}
    check_edits(edits, clauses)
    try:
        data, missed = cio.export_redlines(doc or cio.text_to_docx(text), [
            (clauses.get(e.clause_id, ""), e.quote, e.replacement.strip()) for e in edits])
    except ValueError:  # Word cannot store some control characters
        log.info("Export failed", exc_info=True)
        raise Problem("The wording has a character that Word cannot store. Please retype it.") from None
    not_placed = []
    for e in edits:
        if e.quote in missed:
            missed.remove(e.quote)
            not_placed.append(e.id)
    if len(not_placed) == len(edits):
        raise Problem("None of the edits could be placed in the Word file.", 422)
    return Response(data, media_type=WORD, headers={
        "Content-Disposition": 'attachment; filename="redlined-contract.docx"', "Cache-Control": "no-store",
        "X-Not-Placed": ",".join(i for i in not_placed if i.isascii() and i.isprintable())})


app.mount("/static", StaticFiles(directory=HERE / "web"), name="static")
