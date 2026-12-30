# Second Read

A redlining agent that knows when to ask. It reviews a vendor's contract against the Zycus playbook, proposes exact replacement wording, and returns a Word file with real tracked changes. Anything it cannot prove goes to a person, with the reason.

Built for Track B of the Zycus Product Intern assignment.

## Run it

```
pip install -r requirements.txt
cp .env.example .env      # add your Gemini and Groq keys
python llm.py             # tests both keys
streamlit run app.py
```

Other commands:

```
python run.py samples/northwind.txt          # review in the terminal
python run.py samples/northwind.txt --save   # also keep it as the app's backup run
python -m pytest                             # scripted replies, no tokens used
```

## How it works

| Step | File | What it does |
| --- | --- | --- |
| 1. Splitter | `contract_io.py` | Breaks the contract into clauses (code) |
| 2. Reviewer agent, Gemini | `agents.py` | Calls `lookup_playbook` and `compare_to_limit`, then submits findings |
| 3. Gap check, Gemini | `agents.py` | Lists every term that hurts Zycus, clause by clause. Code sends it to a person unless the reviewer quoted the same text under the rule that covers it |
| 4. Drafter agent, Gemini | `agents.py` | Writes the smallest edit that meets every part of the rule, with one retry |
| 5. Second opinion, Groq | `agents.py` | Judges original clauses and our edits, shuffled and unlabelled |
| 6. Gate | `checks.py` | Five checks in plain code decide what happens to each finding |

`pipeline.py` connects the steps. `llm.py` holds the setup for both providers. If the Gemini model stays busy after two retries, that step restarts once on a second Gemini model. The result shows which model was used.

The app opens on a saved run of the Northwind sample, so looking at it uses no tokens. Live reviews are limited to 20 a day across all visitors. The count also resets when the app restarts.

## How it decides

**Are we sure?** The model never scores its own confidence. A finding must pass every check that applies:

1. The quote is in the contract, word for word.
2. The rule was written for this case. Where a rule depends on a fact, both models answer it separately and code compares the answers.
3. Code gets the same result from the number.
4. A second model from another provider agrees.
5. The new wording meets every part of the rule and adds no name or number from nowhere.

**Is it allowed to act?** Each rule in `playbook.yaml` is set to `suggest` or `escalate`.

| Result | Meaning |
| --- | --- |
| Ready to accept | Sure, and the rule is routine |
| Escalate | Sure, but a senior person must approve |
| Needs your call | A check failed, or no rule covers the term |

If the second model is down, nothing is approved. If the reviewer skips a rule, the app says so.

## The liability cap

The playbook says the cap "must not exceed 12 months". The sample caps the vendor's liability at 3 months, so read literally it passes. But that rule protects Zycus when Zycus is the one paying. Here Zycus is the customer, and a low cap hurts it.

Our first real run got this wrong and passed the clause (`docs/first_run.json`). Now both models say whose liability the clause limits, and code decides whether the rule applies. Here it does not, so the app drafts 12 months, which fits both readings, and asks a person.

## Our additions to the playbook

The rule text is Zycus's own. The `authority`, `limit`, `question`, `applies_if`, `parts` and `needs_fact` fields in `playbook.yaml` are ours. Legal would own them in a real rollout.

## Limits

- The gap check can miss terms. It caught both uncovered terms in the saved Northwind run, but earlier versions missed one or both. Read the whole contract, not only the findings.
- It can also show one problem twice. In the saved run, data ownership and governing law each have a second card.
- Reads .docx files and pasted text. No PDFs, and no text inside tables.
- Refuses files that already have tracked changes.
- Contract text is sent to Google and Groq, so do not upload confidential contracts.
- Not legal advice.
