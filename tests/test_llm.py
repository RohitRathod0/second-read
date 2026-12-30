"""Runs the real HTTP call against a local server that behaves like a provider."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import requests

import agents
import llm


@pytest.fixture
def server(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, "auth": self.headers["Authorization"], **body})
            name, args = ("add", {"a": 1, "b": 2}) if len(body["messages"]) == 2 else ("submit", {"answer": 3})
            call = {"id": "x", "type": "function", "function": {"name": name, "arguments": json.dumps(args)},
                    "extra_content": {"google": {"thought_signature": "SIG"}}}
            data = json.dumps({"id": "1", "object": "chat.completion", "created": 0, "model": body["model"], "choices": [
                {"index": 0, "finish_reason": "tool_calls",
                 "message": {"role": "assistant", "content": None, "reasoning": "drop me", "tool_calls": [call]}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    for v in ("MAIN_PROVIDER", "CHECK_PROVIDER", "GEMINI_MODEL", "GROQ_MODEL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    for name, p in llm.PROVIDERS.items():
        monkeypatch.setitem(p, "base_url", f"http://127.0.0.1:{srv.server_port}/{name}")
        monkeypatch.setenv(p["key"], f"{name}-key")
    yield seen
    srv.shutdown()


@pytest.mark.parametrize("role,provider,model", [("main", "gemini", "gemini-3.5-flash-lite"), ("check", "groq", "openai/gpt-oss-120b")])
def test_each_role_uses_its_provider_and_keeps_signatures(server, role, provider, model):
    submit = llm.tool("submit", "", {"answer": {"type": "integer"}}, ["answer"])
    add = llm.tool("add", "", {"a": {"type": "integer"}, "b": {"type": "integer"}}, ["a", "b"])
    out = llm.run_agent(role, "s", "u", submit, lambda a: (a["answer"], None), [add], {"add": lambda a, b: {"sum": a + b}})
    assert out == 3
    assert server[1]["path"] == f"/{provider}/chat/completions"
    assert server[1]["model"] == model and server[1]["auth"] == f"Bearer {provider}-key"
    history = server[1]["messages"][2]
    assert history["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "SIG"
    assert "reasoning" not in history
    assert server[1].get("reasoning_effort") == ("low" if provider == "gemini" else None)


def test_a_step_can_ask_for_more_effort_on_gemini_only(server):
    submit = llm.tool("submit", "", {"answer": {"type": "integer"}}, ["answer"])
    for role in ("main", "check"):
        llm._call(role, [{"role": "user", "content": "u"}], [submit], effort="medium")
    assert [s.get("reasoning_effort") for s in server] == ["medium", None]


def test_roles_can_be_swapped(monkeypatch):
    monkeypatch.setenv("MAIN_PROVIDER", "groq")
    assert llm.config("main")["name"] == "groq"


class FakeResponse:
    def __init__(self, status, text="", headers=None, body=None):
        self.status_code, self.text, self.headers, self._body = status, text, headers or {}, body
        self.ok = status < 400

    def json(self):
        return self._body


GOOD = FakeResponse(200, body={"choices": [{"message": {"role": "assistant", "content": "hi"}}]})


@pytest.fixture
def script(monkeypatch):
    """Play back a list of responses or exceptions. Returns (posts, sleeps)."""
    posts, sleeps = [], []
    monkeypatch.setenv("GEMINI_API_KEY", "SECRET-KEY")
    monkeypatch.delenv("MAIN_PROVIDER", raising=False)
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)

    def play(*steps):
        steps = list(steps)

        def post(url, **kw):
            posts.append(url)
            step = steps.pop(0)
            if isinstance(step, Exception):
                raise step
            return step
        monkeypatch.setattr(llm.requests, "post", post)
        return posts, sleeps
    return play


def test_retries_busy_and_dropped_connections(script):
    posts, sleeps = script(requests.ConnectionError(), FakeResponse(429, headers={"Retry-After": "99"}), GOOD)
    assert llm._call("main", [], []).model_dump()["content"] == "hi"
    assert len(posts) == 3 and sleeps == [3, 30]


def test_gives_up_after_two_retries(script):
    posts, _ = script(*[FakeResponse(503, "down")] * 3)
    with pytest.raises(llm.LLMError, match="503"):
        llm._call("main", [], [])
    assert len(posts) == 3


def test_other_errors_are_not_retried_and_never_show_the_key(script):
    for step in (FakeResponse(400, "bad key SECRET-KEY"), requests.exceptions.InvalidHeader("Bearer SECRET-KEY")):
        posts, _ = script(step)
        before = len(posts)
        with pytest.raises(llm.LLMError) as e:
            llm._call("main", [], [])
        assert len(posts) == before + 1 and "SECRET-KEY" not in str(e.value)


def test_empty_reply_is_a_clear_error(script):
    script(FakeResponse(200, body={"choices": []}))
    with pytest.raises(llm.LLMError, match="empty"):
        llm._call("main", [], [])


def call_reply(name, args):
    return FakeResponse(200, body={"choices": [{"message": {"role": "assistant", "tool_calls": [
        {"id": "x", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}]})


@pytest.mark.parametrize("busy", [FakeResponse(503, "busy"), FakeResponse(429, "busy"), requests.ReadTimeout()])
def test_busy_model_restarts_the_step_once_on_the_fallback(monkeypatch, busy):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.delenv("MAIN_PROVIDER", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    main, spare = llm.PROVIDERS["gemini"]["model"], llm.PROVIDERS["gemini"]["fallback"]
    sent = []

    def post(url, json, **kw):
        sent.append((json["model"], len(json["messages"])))
        if json["model"] == spare:
            return call_reply("submit_edits", {"edits": [{"id": "F1", "replacement": "new"}]})
        if len(sent) == 1:
            return call_reply("no_such_tool", {})  # the first model gets one turn in, then goes busy
        if isinstance(busy, Exception):
            raise busy
        return busy
    monkeypatch.setattr(llm.requests, "post", post)
    used = llm.track_models()
    assert agents.draft([{"id": "F1"}], "Customer") == {"F1": "new"}
    assert sent == [(main, 2)] + [(main, 4)] * 3 + [(spare, 2)]  # the fallback starts a fresh conversation
    assert used == {"main": [spare]}


def test_other_errors_do_not_use_the_fallback(script):
    posts, _ = script(FakeResponse(400, "bad request"))
    with pytest.raises(llm.LLMError):
        agents.draft([{"id": "F1"}], "Customer")
    assert len(posts) == 1
