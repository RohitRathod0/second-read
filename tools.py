"""Tools the reviewer agent calls."""
from pathlib import Path

import yaml

PLAYBOOK = yaml.safe_load((Path(__file__).parent / "playbook.yaml").read_text(encoding="utf-8"))


def lookup_playbook(rule_ids):
    """Return the full text of the requested rules."""
    out = {}
    for rid in rule_ids:
        r = PLAYBOOK.get(rid)
        out[rid] = {k: r[k] for k in ("rule", "why", "question", "applies_if", "parts") if k in r} if r else "no such rule"
    return out


def breaks_limit(rule_id, value):
    """Apply a rule's number exactly as written. None if the rule has no number."""
    limit = PLAYBOOK[rule_id].get("limit")
    if not limit:
        return None
    return value > limit["value"] if limit["op"] == "max" else value < limit["value"]


def compare_to_limit(rule_id, value):
    result = breaks_limit(rule_id, value)
    if result is None:
        return {"result": "this rule has no number"}
    return {"rule": PLAYBOOK[rule_id]["rule"], "value": value,
            "result": "breaks the rule as written" if result else "meets the rule as written"}
