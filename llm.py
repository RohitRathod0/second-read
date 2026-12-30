"""Gemini and Groq behind one interface.

main  role: reviews and drafts (Gemini by default)
check role: independent second opinion (Groq by default)

Run `python llm.py` to test both keys.
"""
import functools
import json
import logging
import os
import time
from contextvars import ContextVar
from types import SimpleNamespace as NS

import requests
from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger("second_read")

PROVIDERS = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "key": "GEMINI_API_KEY",
        "model_var": "GEMINI_MODEL",
        "model": "gemini-3.5-flash-lite",
        "fallback": "gemini-3.6-flash",
        "timeout": 120,
        "extra": {"reasoning_effort": "low"},
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "key": "GROQ_API_KEY",
        "model_var": "GROQ_MODEL",
        "model": "openai/gpt-oss-120b",
        "fallback": None,
        "timeout": 60,
        "extra": {},
    },
}
ROLES = {"main": ("MAIN_PROVIDER", "gemini"), "check": ("CHECK_PROVIDER", "groq")}
MAX_STEPS = 8
WAITS = (3, 8)  # seconds before each retry, unless the provider sends Retry-After
MAX_WAIT = 30
_used = ContextVar("models_used", default=None)


class LLMError(RuntimeError):
    pass


class Busy(LLMError):
    """Still 429, 503 or timing out after the retries. Another model may work."""


def config(role):
    var, default = ROLES[role]
    name = os.getenv(var) or default
    if name not in PROVIDERS:
        raise LLMError(f"{var} must be gemini or groq, not {name!r}")
    p = PROVIDERS[name]
    return {**p, "name": name, "model": os.getenv(p["model_var"]) or p["model"]}


class Reply:
    """One model message. Keeps the raw dict, so provider fields such as Gemini's extra_content survive."""

    def __init__(self, raw):
        self._raw = {"role": "assistant", **raw}
        self.tool_calls = [NS(id=c.get("id"), function=NS(name=c["function"]["name"],
                                                          arguments=c["function"].get("arguments")))
                           for c in raw.get("tool_calls") or []]

    def model_dump(self, exclude_none=False):
        return {k: v for k, v in self._raw.items() if not (exclude_none and v is None)}


def _wait(response, attempt):
    after = response.headers.get("Retry-After", "") if response is not None else ""
    time.sleep(min(float(after), MAX_WAIT) if after.replace(".", "", 1).isdigit() else WAITS[attempt])


def _call(role, messages, tools, model=None, effort=None):
    """The only function that touches the network. Tests replace it."""
    c = config(role)
    model = model or c["model"]
    key = (os.getenv(c["key"]) or "").strip()
    if not key:
        raise LLMError(f"{c['key']} is not set")
    body = {"model": model, "messages": messages, "tools": tools, "tool_choice": "auto", **c["extra"]}
    if effort and "reasoning_effort" in body:
        body["reasoning_effort"] = effort
    for attempt in range(len(WAITS) + 1):
        r, retry, error = None, False, LLMError
        try:
            r = requests.post(c["base_url"].rstrip("/") + "/chat/completions", json=body, timeout=c["timeout"],
                              headers={"Authorization": f"Bearer {key}"})
            if r.ok:
                return Reply(r.json()["choices"][0]["message"])
            problem = f"HTTP {r.status_code}: {r.text[:500]}"
            retry = r.status_code == 429 or r.status_code >= 500
            error = Busy if r.status_code in (429, 503) else LLMError
        except (requests.ConnectionError, requests.Timeout) as e:
            problem, retry = f"connection failed ({type(e).__name__})", True
            error = Busy if isinstance(e, requests.Timeout) else LLMError
        except requests.JSONDecodeError:
            problem = "the reply was not JSON"
        except (requests.RequestException, UnicodeError) as e:  # its text can hold the key, so name the type only
            problem = f"request failed ({type(e).__name__})"
        except (KeyError, IndexError, TypeError, AttributeError):
            problem = "returned an empty or malformed reply"
        if not retry or attempt == len(WAITS):
            break
        _wait(r, attempt)
    raise error(f"{c['name']} ({model}): {problem.replace(key, '***')}")


def _keep(message):
    """Turn a reply into a history entry. Extra fields inside tool calls stay,
    because Gemini 3 needs its thought signatures sent back."""
    d = message.model_dump(exclude_none=True)
    return {k: d[k] for k in ("role", "content", "tool_calls") if k in d}


def tool(name, description, properties, required):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}


def with_fallback(role):
    """If the model stays busy, run the whole agent step once more, from the beginning, on the fallback model."""
    def wrap(step):
        @functools.wraps(step)
        def run(*args, **kw):
            try:
                return step(*args, **kw)
            except Busy:
                c = config(role)
                if not c["fallback"] or c["fallback"] == c["model"]:
                    raise
                log.warning("%s is busy, restarting the step on %s", c["model"], c["fallback"], exc_info=True)
                return step(*args, **kw, model=c["fallback"])
        return run
    return wrap


def track_models():
    """Start recording which models finish a step. Returns {role: [model, ...]}, filled in as steps finish."""
    used = {}
    _used.set(used)
    return used


def run_agent(role, system, user, submit, validate, tools=(), handlers=None, on_event=None, model=None,
              effort=None):
    """Let the model call tools until it submits an answer that passes `validate`.

    validate(args) returns (result, error). An error goes back to the model to fix.
    """
    handlers = handlers or {}
    submit_name = submit["function"]["name"]
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    for _ in range(MAX_STEPS):
        reply = _call(role, messages, [*tools, submit], model, effort)
        messages.append(_keep(reply))
        if not reply.tool_calls:
            messages.append({"role": "user", "content": f"Answer by calling {submit_name}."})
            continue
        done = None
        for call in reply.tool_calls:
            name = call.function.name
            try:
                args = json.loads(call.function.arguments or "{}")
                if name == submit_name:
                    done, error = validate(args)
                    output = {"error": error} if error else {"ok": True}
                elif name in handlers:
                    output = handlers[name](**args)
                else:
                    output = {"error": f"unknown tool {name}"}
            except (ValueError, TypeError, KeyError) as e:
                output = {"error": str(e)}
            if on_event:
                on_event(name, output)
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": json.dumps(output)})
        if done is not None:
            used, name = _used.get(), model or config(role)["model"]
            if used is not None and name not in used.setdefault(role, []):
                used[role].append(name)
            return done
    raise LLMError(f"The {role} model did not finish in {MAX_STEPS} steps")


if __name__ == "__main__":
    ping = tool("submit", "Submit the answer", {"answer": {"type": "integer"}}, ["answer"])
    add = tool("add", "Add two integers", {"a": {"type": "integer"}, "b": {"type": "integer"}}, ["a", "b"])
    for r in ROLES:
        try:
            c = config(r)
            out = run_agent(r, "Use the add tool, then submit the result.", "What is 17 + 25?", ping,
                            lambda a: (a["answer"], None), [add], {"add": lambda a, b: {"sum": a + b}})
            print(f"{r:5} {c['name']} {c['model']}: {'OK' if out == 42 else f'wrong answer {out}'}")
        except LLMError as e:
            print(f"{r:5} FAILED: {e}")
