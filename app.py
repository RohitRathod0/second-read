"""Second Read: the screen. All decisions are made in pipeline.py and checks.py."""
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

import contract_io as cio
import llm
from pipeline import Review, run_review
from tools import PLAYBOOK

log = logging.getLogger("second_read")
HERE = Path(__file__).parent
DAILY_LIMIT = 20  # live reviews per day, all visitors together
SAMPLES = {"Northwind (the assignment sample)": "northwind", "Fully compliant version": "compliant",
           "Vague wording version": "vague"}
GROUPS = [("ready", "Ready to accept", "The agent is sure, and the rule is routine."),
          ("escalate", "Escalate", "The agent is sure, but a senior person must approve."),
          ("needs_call", "Needs your call", "The agent is not sure, and says why.")]
MARK = {True: "✅", False: "❌", None: "➖"}
BLURB = {"lookup_playbook": "looked up the playbook", "compare_to_limit": "checked a number against a rule",
         "submit_review": "submitted its review", "submit_edits": "submitted its edits",
         "submit_other_terms": "checked every clause for terms no rule covers",
         "submit_verdicts": "submitted its verdicts"}

st.set_page_config(page_title="Second Read", page_icon="📝", layout="wide")
st.title("Second Read")
st.write("Reviews a vendor's contract against the Zycus playbook. It edits only what it can prove, "
         "and asks you about the rest.")

left, right = st.columns([2, 1])
source = left.radio("Contract", [*SAMPLES, "Upload a Word file", "Paste text"], horizontal=True)
role = right.selectbox("Zycus is the", ["Customer", "Vendor"])

doc, text, stem = None, "", None
try:
    if source in SAMPLES:
        stem = SAMPLES[source]
        text = (HERE / "samples" / f"{stem}.txt").read_text(encoding="utf-8")
    elif source == "Paste text":
        text = st.text_area("Contract text", height=240)
    elif upload := st.file_uploader("Word file (.docx)", type="docx"):
        doc, text = cio.open_docx(upload.getvalue())
        if doc.tables:
            st.warning("Text inside tables is not reviewed.")
except Exception as e:
    st.error(f"Could not read this file. {e}")

if text:
    with st.expander("Read the contract"):
        st.text(text)


def show(review, saved):
    st.session_state.result = {"review": review, "saved": saved, "text": text,
                               "doc": doc or cio.text_to_docx(text), "run": st.session_state.get("runs", 0) + 1}
    st.session_state.runs = st.session_state.result["run"]


@st.cache_resource
def usage():
    """One counter shared by every visitor. It resets each day (UTC) and when the app restarts."""
    return {"day": None, "used": 0, "lock": threading.Lock()}


def take_slot():
    """Count one live review. False if today's limit is used up."""
    u, today = usage(), datetime.now(timezone.utc).date()
    with u["lock"]:
        if u["day"] != today:
            u["day"], u["used"] = today, 0
        if u["used"] >= DAILY_LIMIT:
            return False
        u["used"] += 1
        return True


a, b, _ = st.columns([1, 1, 3])
clicked = a.button("Review contract", type="primary", disabled=not text.strip())
if clicked and not take_slot():
    st.warning(f"Today's limit of {DAILY_LIMIT} live reviews has been reached. Please try again tomorrow. "
               "You can still open the saved run for the Northwind sample.")
elif clicked:
    st.session_state.pop("result", None)
    with st.status("Reviewing…", expanded=True) as status:
        def on_event(agent, name, output):
            error = output.get("error") if isinstance(output, dict) else None
            st.write(f"**{agent}** " + (f"was asked to fix: {error}" if error else BLURB.get(name, name)))
        try:
            show(run_review(text, role, on_event), saved=False)
            status.update(label="Review finished", state="complete", expanded=False)
        except llm.LLMError:
            log.exception("Live review failed")
            status.update(label="Review stopped", state="error")
            st.error("The AI service is not available right now. Please try again in a few minutes.")
        except ValueError as e:
            status.update(label="Review stopped", state="error")
            st.error(str(e))

backup = HERE / "saved_runs" / f"{stem}.json"
first_open = "opened" not in st.session_state  # the page opens on the Northwind sample
st.session_state.opened = True
if stem and role == "Customer" and backup.exists() and (b.button("Open saved run") or first_open):
    show(Review.model_validate_json(backup.read_text(encoding="utf-8")), saved=True)

if "result" not in st.session_state:
    st.stop()

res = st.session_state.result
review, run = res["review"], res["run"]
if res["text"] != text or review.role != role:
    st.info("These results are for the contract you reviewed earlier. Press Review contract to update them.")
if res["saved"]:
    st.warning(f"This is a saved run from {review.created}, not a live one.")
for w in review.warnings:
    st.warning(w)

for col, (route, name, _) in zip(st.columns(4), [*GROUPS, ("meets", "Meets the playbook", "")]):
    col.metric(name, sum(f.route == route for f in review.findings))
st.caption(f"{review.seconds}s · main agent: {review.models['main']} · second opinion: {review.models['check']}")

texts = {c.id: c.text for c in review.clauses}
edits = []
for route, name, blurb in GROUPS:
    group = [f for f in review.findings if f.route == route]
    if not group:
        continue
    st.subheader(name)
    st.caption(blurb)
    for f in group:
        where = f"Clause {f.clause_id}" if f.clause_id else "Not found"
        with st.expander(f"{where}: {f.title}", expanded=True):
            if f.reason != f.why_route:
                st.write(f.reason)
            st.write(f"**Why it is here:** {f.why_route}.")
            if f.rule_id:
                st.caption("Playbook: " + PLAYBOOK[f.rule_id]["rule"])
            key = f"{run}-{f.id}"
            located = f.clause_id and cio.locate(texts[f.clause_id], f.quote)
            if located:
                old, new = st.columns(2)
                old.caption("Contract says")
                old.container(border=True).text(f.quote)
                wording = new.text_area("Proposed wording (you can edit it)", f.replacement, key=f"new-{key}",
                                        placeholder="The agent proposes no edit here. Write one if you want it.")
                accept = "Accept, senior approval given" if route == "escalate" else "Accept"
                choice = st.radio("Decision", ["Undecided", accept, "Keep the contract's wording"],
                                  horizontal=True, key=f"pick-{key}")
                if choice == accept:
                    if not wording.strip():
                        st.error("Write the new wording first.")
                    elif "[" in wording:
                        st.error("Fill in the blank in [brackets] first.")
                    else:
                        edits.append((texts[f.clause_id], f.quote, wording.strip()))
            if f.checks:
                st.markdown("\n".join(f"- {MARK[c.passed]} {c.name}: {c.note}" for c in f.checks))

st.subheader("Every clause")
rows = []
for c in review.clauses:
    found = [f for f in review.findings if f.clause_id == c.id]
    names = {r: n for r, n, _ in GROUPS} | {"meets": "Meets the playbook"}
    rows.append({"Clause": c.id, "Title": c.title,
                 "Result": "; ".join(f"{f.title}: {names[f.route]}" for f in found) or "No playbook rule applies"})
st.dataframe(rows, hide_index=True, width="stretch")

if edits:
    data, missed = cio.export_redlines(res["doc"], edits)
    for q in missed:
        st.error(f"This edit could not be placed in the Word file: {q}")
    st.download_button(f"Download Word file with {len(edits) - len(missed)} tracked changes", data,
                       "redlined-contract.docx", type="primary")
else:
    st.caption("Accept at least one edit to download the Word file.")
