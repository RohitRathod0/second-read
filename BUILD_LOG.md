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

## 5. The first finished run missed the liability cap and two uncovered terms
- **Saw:** Northwind gave 2 ready, 3 escalate, 1 needs your call and 1 meets, not the expected 2, 3 and 4. The 3-month liability cap was marked as meeting the playbook. The 2% late interest and the exclusion of indirect damages were not reported at all.
- **Cause:** The reviewer (`gemini-3.5-flash-lite`) read the cap rule literally and said its assumption held, although only the vendor's liability is capped. The second model also said compliant, so the gate had nothing to stop it. The gate checks a skipped rule, but it cannot notice a skipped term that no rule covers.
- **Fix:** Open. The saved run is kept exactly as the models produced it.
