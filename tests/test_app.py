import shutil
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import llm
from fakes import FakeModels
from pipeline import run_review

ROOT = Path(__file__).parent.parent


@pytest.fixture
def home(tmp_path):
    """A copy of the app with no saved runs, so tests never touch the real ones."""
    shutil.copy(ROOT / "app.py", tmp_path)
    shutil.copytree(ROOT / "samples", tmp_path / "samples")
    (tmp_path / "saved_runs").mkdir()
    st.cache_resource.clear()
    yield tmp_path
    st.cache_resource.clear()


def open_app(home):
    return AppTest.from_file(str(home / "app.py"), default_timeout=30).run()


def save_run(home):
    text = (home / "samples" / "northwind.txt").read_text(encoding="utf-8")
    (home / "saved_runs" / "northwind.json").write_text(run_review(text, "Customer").model_dump_json(), encoding="utf-8")


def test_review_and_accept(monkeypatch, home):
    monkeypatch.setattr(llm, "_call", FakeModels())
    at = open_app(home)
    assert not at.exception and not at.metric
    at.button[0].click().run()
    assert not at.exception
    assert [m.value for m in at.metric] == ["2", "3", "4", "0"]
    at.radio(key="pick-1-F1").set_value("Accept").run()
    assert not at.exception and not at.error
    law = next(r for r in at.radio if r.key == "pick-1-F7")
    law.set_value("Accept").run()
    assert "brackets" in at.error[0].value


def test_saved_run_shows_on_first_open_without_a_model_call(monkeypatch, home):
    fake = FakeModels()
    monkeypatch.setattr(llm, "_call", fake)
    save_run(home)
    fake.calls.clear()
    at = open_app(home)
    assert not at.exception and not fake.calls
    assert [m.value for m in at.metric] == ["2", "3", "4", "0"]
    assert "saved run" in at.warning[0].value
    at.button[0].click().run()  # a live review replaces it, and it does not come back by itself
    assert fake.calls and not at.warning


def test_daily_limit_is_shared_and_keeps_the_saved_run(monkeypatch, home):
    fake = FakeModels()
    monkeypatch.setattr(llm, "_call", fake)
    save_run(home)
    app = home / "app.py"
    app.write_text(app.read_text(encoding="utf-8").replace("DAILY_LIMIT = 20", "DAILY_LIMIT = 1"), encoding="utf-8")
    first = open_app(home)
    first.button[0].click().run()
    assert not first.warning
    fake.calls.clear()
    other = open_app(home)
    other.button[0].click().run()
    assert not other.exception and not fake.calls
    assert "limit of 1 live reviews" in other.warning[0].value
    assert "saved run" in other.warning[1].value and len(other.metric) == 4


def test_provider_error_is_short_and_logged(monkeypatch, home, caplog):
    def call(*_):
        raise llm.LLMError("gemini: 429 quota detail")
    monkeypatch.setattr(llm, "_call", call)
    at = open_app(home)
    at.button[0].click().run()
    assert not at.exception and len(at.error) == 1
    assert "not available right now" in at.error[0].value and "429" not in at.error[0].value
    assert "429 quota detail" in caplog.text


def test_second_model_error_is_short_and_logged(monkeypatch, home, caplog):
    fake = FakeModels()

    def call(role, messages, tools, model=None, effort=None):
        if role == "check":
            raise llm.LLMError("groq: 429 quota detail")
        return fake(role, messages, tools)
    monkeypatch.setattr(llm, "_call", call)
    at = open_app(home)
    at.button[0].click().run()
    assert not at.exception and at.warning and not any("429" in w.value for w in at.warning)
    assert "429 quota detail" in caplog.text
