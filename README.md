# Second Read

Live app: https://second-read-ten.vercel.app/

A redlining agent that knows when to ask. It reviews a vendor's contract against the Zycus playbook, proposes exact replacement wording, and returns a Word file with real tracked changes. Anything it cannot prove goes to a person, with the reason.

Built for Track B of the Zycus Product Intern assignment.

## Test it in 2 minutes

1. Open https://second-read-ten.vercel.app/. To use your own computer instead, follow "Run it" below and open http://127.0.0.1:8000.
2. Keep "Try the sample contract" selected and press "Review this contract". It usually takes under a minute.
3. Press "Accept change" on the first card.
4. Press "Download Word file" and open it in Word. The change is there as a tracked change.
5. Press "Start over" and choose "Paste text". Paste the text of `samples/northwind.txt` with "15 days" changed to "45 days", and review it. Payment terms should now be listed under "Meets the rules".

If a live review fails, "See a saved example instead" shows an earlier real run.

## Run it

```
pip install -r requirements-dev.txt
cp .env.example .env      # add your Gemini and Groq keys
python llm.py             # tests both keys
uvicorn server:app --reload
```

Then open http://127.0.0.1:8000.

Other commands:

```
python run.py samples/northwind.txt          # review in the terminal
python run.py samples/northwind.txt --save   # also keep it as the app's saved run
python -m pytest                             # scripted replies, no tokens used
```

## Put it on Vercel

Import this repo as one project. `server.py` holds the FastAPI app and also serves the page, so there is no build step. Add `GEMINI_API_KEY` and `GROQ_API_KEY` as environment variables. The app writes nothing to disk.

- A review runs inside one request and streams its progress. If Gemini is very slow, the review can hit Vercel's time limit for a function and stop with an error.
- The limit of 20 live reviews a day is approximate on Vercel. Each running copy of the server counts for itself, and the count is lost when a copy restarts. For a firm cap, set spending limits with Google and Groq.

## Results with real models

One saved run of each sample, kept as the models produced it. The page shows them only when asked, labelled "Saved example, not live". The compliant and vague runs were made just before the last two changes (entries 7 and 11 in `BUILD_LOG.md`).

| Sample | Simple fixes | Needs senior approval | Needs your decision | Meets the rules | Notes |
| --- | --- | --- | --- | --- | --- |
| Northwind | 2 | 3 | 4 | 0 | All seven rules and both uncovered terms were found. Governing law and the late interest each have a [blank] that a person must fill in |
| Fully compliant | 0 | 0 | 1 | 7 | No rule edits, as hoped. The one card is a false alarm: it flags a data clause that is fine for Zycus |
| Vague wording | 0 | 0 | 7 | 0 | Nothing was approved. It drafts wording for a person to consider. The data ownership draft still lets the vendor "retain insights" |

## How it works

```mermaid
flowchart TD
    IN["Contract<br/>pasted text, Word or PDF"]:::person
    SPLIT["Splitter<br/>breaks it into clauses"]:::code
    PB[("playbook.yaml<br/>Zycus's rules")]:::code
    REV["Reviewer agent<br/>Gemini"]:::gemini
    GAP["Gap check<br/>Gemini"]:::gemini
    MERGE["Compare and merge<br/>one passage, one finding"]:::code
    DRAFT["Drafter agent<br/>Gemini"]:::gemini
    JUDGE["Second opinion<br/>Groq"]:::groq
    GATE{"Gate<br/>five checks in code"}:::code
    MEETS["Meets the rules"]:::code
    READY["Simple fixes"]:::person
    SENIOR["Needs senior approval"]:::person
    CALL["Needs your decision"]:::person
    HUMAN["A person accepts, edits<br/>or keeps the original"]:::person
    OUT["Word file with<br/>tracked changes"]:::code

    IN --> SPLIT
    SPLIT --> REV
    SPLIT --> GAP
    PB -. "looked up with tools" .-> REV
    REV -- "findings on each rule" --> MERGE
    GAP -- "terms that hurt Zycus" --> MERGE
    MERGE -- "wording to fix" --> DRAFT
    MERGE -- "original clauses" --> JUDGE
    DRAFT -- "edited clauses" --> JUDGE
    JUDGE -. "one retry for a bad draft" .-> DRAFT
    JUDGE --> GATE
    GATE -- "no change needed" --> MEETS
    GATE -- "sure, routine rule" --> READY
    GATE -- "sure, serious rule" --> SENIOR
    GATE -- "a check failed" --> CALL
    DRAFT -- "no rule covers it" --> CALL
    READY --> HUMAN
    SENIOR --> HUMAN
    CALL --> HUMAN
    HUMAN --> OUT

    classDef gemini fill:#dbe6fb,stroke:#1f4079,color:#14213d
    classDef groq fill:#fbe8c6,stroke:#8a5300,color:#3d2600
    classDef code fill:#ececec,stroke:#666666,color:#222222
    classDef person fill:#d9f0df,stroke:#2b6b3f,color:#12351d
```

Blue is Gemini, orange is Groq, grey is plain code, and green is where people come in.

| Step | File | What it does |
| --- | --- | --- |
| 1. Splitter | `contract_io.py` | Breaks the contract into clauses (code) |
| 2. Reviewer agent, Gemini | `agents.py` | Calls `lookup_playbook` and `compare_to_limit`, then submits findings |
| 3. Gap check, Gemini | `agents.py` | Lists every term that hurts Zycus, clause by clause. Code sends it to a person unless the reviewer quoted the same text under the rule that covers it. A term that overlaps a finding joins that finding, so one passage has one card |
| 4. Drafter agent, Gemini | `agents.py` | Writes the smallest edit that meets every part of the rule, with one retry. For a term no rule covers, suggests safer wording with a [blank] for any new number or choice |
| 5. Second opinion, Groq | `agents.py` | Judges original clauses and our edits, shuffled and unlabelled |
| 6. Gate | `checks.py` | Five checks in plain code decide what happens to each finding |

`pipeline.py` connects the steps. `server.py` serves them, and `web/` is the page. `llm.py` holds the setup for both providers. If the Gemini model stays busy after two retries, that step restarts once on a second Gemini model. The result shows which model was used.

The page shows one step at a time: choose a contract, watch the review, decide on each finding. Saved examples use no tokens. The page and the server both refuse two edits to the same words.

Contracts can be pasted, or uploaded as .docx or .pdf. A PDF has no Word layout to keep, so its download is a new Word file with the same text and tracked changes. If the upload is Zycus's assignment pack, only the contract section is read, so the answer section never reaches a model.

## How it decides

**Are we sure?** The model never scores its own confidence. A finding must pass every check that applies:

1. The quote is in the contract, word for word.
2. The rule was written for this case. Where a rule depends on a fact, both models answer it separately and code compares the answers.
3. Code gets the same result from the number.
4. A second model from another provider agrees.
5. The new wording meets every part of the rule and adds no name or number from nowhere. Some parts also list words, and the edited clause must contain at least one of them. This word check proves that a point is mentioned, not that it is right.

**Is it allowed to act?** Each rule in `playbook.yaml` is set to `suggest` or `escalate`.

| Result | Meaning |
| --- | --- |
| Simple fixes | Sure, and the rule is routine |
| Needs senior approval | Sure, but a senior person must approve |
| Needs your decision | A check failed, or no rule covers the term |

**How serious is it?** Code sets this from the same playbook setting: `suggest` is "Minor, negotiable", `escalate` is "Serious", and a term with no rule is "Not rated by the playbook".

Wording for a term no rule covers is labelled "Suggestion, not backed by a playbook rule". It always needs your decision, and the second model does not check it. If the model makes up a number there, code replaces it with [NUMBER], and the edit cannot be accepted until someone fills it in.

If the second model is down, nothing is approved. If the reviewer skips a rule, the app says so.

## The liability cap

The playbook says the cap "must not exceed 12 months". The sample caps the vendor's liability at 3 months, so read literally it passes. But that rule protects Zycus when Zycus is the one paying. Here Zycus is the customer, and a low cap hurts it.

Our first real run got this wrong and passed the clause (`docs/first_run.json`). Now both models say whose liability the clause limits, and code decides whether the rule applies. Here it does not, so the app drafts 12 months, which fits both readings, and asks a person.

The card says "Likely deviation: 3 months is below 12 months". **That reading is ours, not Zycus's.** The playbook only sets a maximum. We treat the same 12 months as a minimum when the other side's liability is limited, to explain the finding. It is never shown to a model, and it never decides the result.

## Our additions to the playbook

The rule text is Zycus's own. The `authority`, `limit`, `question`, `applies_if`, `other_side`, `parts` and `needs_fact` fields in `playbook.yaml` are ours. Legal would own them in a real rollout.

## Limits

- Zycus is always the customer. The app does not review contracts where Zycus is the vendor.
- A "simple fix" can still be wrong. In an earlier run the second model passed an auto-renewal edit that met only half the rule. The word check now catches that case, but only for rules that list words. Read each edit before accepting it.
- The gap check can miss terms. It caught both uncovered terms in the saved Northwind run, but earlier versions missed one or both. Read the whole contract, not only the findings.
- It can also raise a false alarm. In the compliant run it flags a data clause that is fine for Zycus.
- Drafts can leave a problem in place. In the vague run the data ownership draft still lets the vendor "retain insights".
- Reads .docx and .pdf files up to 2 MB, PDFs up to 50 pages, and pasted text. No scanned or encrypted PDFs, and no text inside Word tables.
- PDF text is rebuilt from wrapped lines. Unusual layouts, such as two columns, may come out in the wrong order, so check the contract pane.
- Refuses files that already have tracked changes.
- Contract text is sent to Google and Groq, so do not upload confidential contracts.
- Not legal advice.
