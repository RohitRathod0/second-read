# Build log

Real failures only, written as they happened. Format: what we saw, the cause, the fix.

## 1. The assignment file leaked its own answers to the agent
- **Saw:** A check on the real Track B file showed the first "clause" contained the line saying several clauses deviate from the playbook and the agent must catch them.
- **Cause:** The reader skipped the answer key in section 4 but kept the intro line above the contract title.
- **Fix:** `_contract_paragraphs` in `contract_io.py` now starts at the contract title. `test_answer_key_never_reaches_the_agent` covers it.

## 2. A name clash stopped the pipeline from loading
- **Saw:** `AttributeError: 'list' object has no attribute 'Check'` on import.
- **Cause:** AI-written code had a field named `checks` inside a class, which hid the `checks` module used on the same line.
- **Fix:** Imported the module as `gatekeeper` in `pipeline.py`.

## 3. Windows blocked a library the model client needs
- **Saw:** `python llm.py` failed for both roles with `DLL load failed while importing jiter: An Application Control policy has blocked this file`. Two tests in `test_llm.py` failed the same way.
- **Cause:** The `openai` package needs `jiter`, whose compiled file is unsigned. Smart App Control on the build laptop blocks it before any request is sent. The project code is not at fault.
- **Fix:** Removed `openai`. `_call` in `llm.py` now uses `requests`, and both roles answer.

## 4. Gemini was overloaded during the first real reviews
- **Saw:** The first Northwind run stopped partway with `HTTP 503: This model is currently experiencing high demand`. The rerun stopped with a 60-second read timeout. Neither finished.
- **Cause:** `gemini-3.8-flash` was overloaded. One tiny tool call to it still timed out after 120 seconds, while `gemini-3.5-flash-lite` answered in 1.3 seconds and `gemini-3.6-flash` in 22.
- **Fix:** The default is now `gemini-3.5-flash-lite`, with low reasoning effort and a 120-second timeout for Gemini. If it stays busy after two retries, the agent step restarts once from the beginning on `gemini-3.6-flash`. The next real run finished in 13.8 seconds without needing the fallback.

## 5. A liability cap that hurts Zycus passed every check
- **Saw:** In the first finished run (`docs/first_run.json`), a 3-month cap on the vendor's liability was marked as meeting the playbook.
- **Cause:** The rule says "must not exceed 12 months", so 3 months passes if read literally. The gate trusted the reviewer's own yes or no on whether the rule's assumption held, and the reviewer said yes. The second model was never asked.
- **Fix:** Both models now answer a plain question of fact on their own: whose liability does this clause limit? Code compares the answers with `applies_if` in `playbook.yaml`. A wrong side or a disagreement goes to a person. In both later real runs the cap went to "Needs your call" with a 12-month draft.

## 6. Terms that no rule covers were skipped
- **Saw:** The first finished run did not mention the 2% late interest or the exclusion of indirect damages.
- **Cause:** Finding them was one line at the end of the reviewer's prompt, and nothing checked that it had been done.
- **Fix, first two tries:** A separate gap check had to answer for every clause, and code rejected the answer if a clause was missing. The next real run caught the interest but not the damages exclusion. We then made the model name the rule that covers each term. The run after that caught neither.
- **Fix, third try:** Code no longer trusts the word "covered". A term counts as covered only if the reviewer quoted the same text under that same rule. Anything else goes to a person. This step also uses medium reasoning effort. The next real run caught both terms, and that is the saved run.
- **Still true:** Code cannot notice a term the model never lists. The stricter check also adds extra cards: two in the saved run, on data ownership and governing law. Their label says no rule covers them, although the model had linked the same text to a rule as well.

## 7. An edit that met half a rule was marked ready
- **Saw:** The auto-renewal edit changed 10 days to 30 but left out "cancellable without penalty". The second model still passed it.
- **Cause:** The rule asks for two things and was judged as one.
- **Fix:** Rules can now list `parts`. The drafter sees them, the second model judges the edit against each part separately, and every part must pass. The next runs drafted both halves.
- **Seen again:** In the last Northwind run the edit left out the penalty half, and the second model called that part compliant although the text does not mention it. The split helps, but it depends on the second model.
- **Second fix:** The second model is now told that silence on a required point is a breach. Code no longer relies on that alone: a part can list words, and the edited clause must contain at least one. If it does not, the drafter gets one retry with that reason, then the finding goes to a person. In the next real run the edit included "without penalty" at the first try, so only the tests have shown the word check failing an edit.

## 8. The liability card argued with itself
- **Saw:** The card showed the reviewer's reason, "within the 12-month limit", above a line saying the playbook does not settle it. It also said the second model disagreed, when both models had said compliant.
- **Cause:** Code changed the verdict to unclear but kept the reviewer's reason, and compared the second model with the changed verdict.
- **Fix:** When the rule was not written for the case, the card shows only the code's explanation. The second model is compared with the reviewer's own verdict.

## 9. Edits lost their full stop
- **Saw:** The auto-renewal quote ended with a full stop and the edit did not, so the new wording ran into the next sentence.
- **Cause:** The model often drops the last mark, and no check looked at it.
- **Fix:** `tidy_end` in `checks.py` puts back a mark the quote had, and removes one the contract already has right after the quote.

## 10. One passage had two cards
- **Saw:** Data ownership and governing law each had a rule card and an uncovered-term card on overlapping words. Only one could be edited, and the rule card's edit left the rest of the sentence as it was.
- **Cause:** The reviewer quoted part of a sentence and the gap check quoted all of it.
- **Fix:** Code stretches the finding's quote over both, unless that would run into another finding or paragraph. The drafter and the second model get the extra concern too. A finding that meets its rule is never merged, because that would hide the concern.

## 11. A suggestion invented an interest rate
- **Saw:** For the 2% late interest, the drafter suggested "1% per month" instead of leaving a blank.
- **Cause:** The check for numbers "from nowhere" compared with the whole contract, and 1 is there as a clause number.
- **Fix:** A suggestion may only reuse numbers from the words it replaces. In the next run the wording for this term failed the check twice, so code dropped it and the card has no suggestion.
- **Second fix:** Dropping it left the person with nothing. Code now replaces an invented number with [NUMBER] and keeps the rest. The next real run gave "the lesser of [NUMBER]% per month or the maximum rate permitted by applicable law".

## 12. A print time cut four clauses off a PDF
- **Saw:** A PDF of the assignment pack printed from Chrome came back starting at clause 5. The hand-made test PDFs had all passed.
- **Cause:** The contract title was found by looking for a line in capitals. "12/30/26, 3:25 PM", printed at the foot of the page, counts as capitals.
- **Fix:** The title must come before the first numbered clause, and page dates, addresses and repeated headers are removed. Tests cover both.

## 13. The page confused first-time users
- **Saw:** People opening the page for the first time did not know what to do.
- **Cause:** It opened on a finished saved review, with the contract, all nine cards and the controls on one screen.
- **Fix:** The page now shows one step at a time: choose, review, decide. Saved results appear only when asked, and one card is open at a time.
