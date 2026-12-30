"""Scripted model replies, so tests cost no tokens. These are written by hand, not real model output."""
import json
import re
from types import SimpleNamespace as NS

RULES = ["liability_cap", "termination_notice", "auto_renewal", "data_ownership", "indemnification",
         "payment_terms", "governing_law"]


def item(clause, rule, quote, verdict, value=None, party="not_applicable"):
    d = dict(clause_id=clause, rule_id=rule, quote=quote, verdict=verdict, reason=f"{rule} reason", limited_party=party)
    return d if value is None else {**d, "contract_value": value}


ITEMS = [
    item("1", "auto_renewal", "written notice of non-renewal at least 10 days prior to the end of the then-current term", "breach", 10),
    item("1", "termination_notice", "7 days' written notice", "breach", 7),
    item("2", "payment_terms", "within 15 days of receipt", "breach", 15),
    item("3", "liability_cap", "the fees paid by Customer in the three (3) months preceding the claim", "breach", 3, "counterparty"),
    item("4", "indemnification", "Vendor shall have no indemnification obligations to Customer under this Agreement", "breach"),
    item("5", "data_ownership", "shall be owned by Vendor, and Vendor may use such data to improve its products and services generally", "breach"),
    item("6", "governing_law", "the jurisdiction in which Vendor's headquarters is located", "breach"),
]
OTHER = {
    "2": ["Late payments shall accrue interest at 2% per month"],
    "3": ["IN NO EVENT SHALL VENDOR BE LIABLE FOR ANY INDIRECT, INCIDENTAL, OR CONSEQUENTIAL DAMAGES"],
}
EDITS = {
    "auto_renewal": "written notice of non-renewal, without penalty, at least 30 days prior to the end of the then-current term",
    "termination_notice": "30 days' written notice",
    "payment_terms": "within 30 days of receipt",
    "liability_cap": "THE FEES PAID BY CUSTOMER IN THE TWELVE (12) MONTHS PRECEDING THE CLAIM",
    "indemnification": "Vendor shall indemnify, defend, and hold harmless Customer on the same terms",
    "data_ownership": "shall be owned by Customer, and Vendor may use such data only to provide the services",
    "governing_law": "[JURISDICTION]",
}


def reply(*calls):
    tcs = [NS(id=f"c{n}", function=NS(name=name, arguments=json.dumps(args))) for n, (name, args) in enumerate(calls)]
    dump = {"role": "assistant", "tool_calls": [
        {"id": t.id, "type": "function", "function": {"name": t.function.name, "arguments": t.function.arguments}} for t in tcs]}
    return NS(tool_calls=tcs, model_dump=lambda exclude_none=True: dump)


class FakeModels:
    """Replaces llm._call."""

    def __init__(self, items=ITEMS, edits=EDITS, judge=None, party="counterparty", other=OTHER, skip_once=None, covered=None,
                 suggest="Suggested wording with [NUMBER]"):
        """judge: verdict for one payload item. party: the second model's answer to a rule's question.
        covered: {quote: rule id} for terms the gap check says a rule covers.
        skip_once: a clause id the gap check forgets on its first try."""
        self.items, self.edits, self.judge = items, edits, judge
        self.party, self.other, self.skip_once, self.covered = party, other, skip_once, covered or {}
        self.suggest = suggest  # wording for terms no rule covers
        self.calls, self.payloads, self.efforts = [], [], {}
        self.seen = ""  # everything any model was sent

    def __call__(self, role, messages, tools, model=None, effort=None):
        submit = tools[-1]["function"]["name"]
        self.efforts[submit] = effort
        self.seen += json.dumps([messages, tools])
        self.calls.append((role, submit))
        if submit == "submit_review":
            if len(messages) == 2:
                return reply(("lookup_playbook", {"rule_ids": RULES}), ("compare_to_limit", {"rule_id": "liability_cap", "value": 3}))
            return reply(("submit_review", {"items": self.items}))
        if submit == "submit_other_terms":
            ids = re.findall(r'<clause id="([^"]+)">', messages[1]["content"])
            if self.skip_once and len(messages) == 2:
                ids.remove(self.skip_once)
            return reply((submit, {"rows": [{"clause_id": i, "terms": [
                {"quote": q, "covered_by": self.covered.get(q, "none"), "reason": "no rule covers this"}
                for q in self.other.get(i, [])]} for i in ids]}))
        payload = json.loads(messages[1]["content"])
        self.payloads.append((submit, payload))
        if submit == "submit_edits":
            from tools import PLAYBOOK
            by_rule = {PLAYBOOK[r]["rule"]: e for r, e in self.edits.items()}
            return reply(("submit_edits", {"edits": [{"id": p["id"], "replacement": by_rule[p["rule"]] if "rule" in p else self.suggest} for p in payload]}))
        good = list(self.edits.values())
        judge = self.judge or (lambda p: "compliant" if any(g in p["text"] for g in good) else "breach")
        return reply(("submit_verdicts", {"verdicts": [
            {"id": p["id"], "verdict": judge(p), **({"limited_party": self.party} if "question" in p else {})}
            for p in payload]}))
