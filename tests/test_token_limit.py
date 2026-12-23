"""Tests für das Kontextfenster der lokalen KI und die Warnung bei erreichtem Token-Limit."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication
import requests

from renamepaper import local_llm
from renamepaper.config import ConfigStore
from renamepaper.extractor import FastExtractionResult, enrich_with_ai_stage
from renamepaper.gui.edit_dialog import EditPaperDialog
from renamepaper.gui.main_window import MainWindow
from renamepaper.local_llm import LocalTitleLLM, context_tokens_for_model, take_token_limit_state
from renamepaper.models import AppSettings, PaperItem, PaperMetadata, RenameStatus

GOOD_JSON = json.dumps({"doc_type": "document", "date": "2026_12", "title": "Rechnung-Röstmarket"})


def _response(status: int, body: dict) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status
    resp._content = json.dumps(body).encode("utf-8")
    return resp


def _ok(content: str, finish: str = "stop", used: int = 40) -> requests.Response:
    return _response(
        200,
        {
            "choices": [{"finish_reason": finish, "message": {"content": content}}],
            "usage": {"completion_tokens": used},
        },
    )


def _too_long() -> requests.Response:
    return _response(400, {"error": {"code": 400, "type": "exceed_context_size_error", "message": "too long"}})


@pytest.fixture
def fake_llm(monkeypatch):
    """Ersetzt nur Prozess und HTTP; Anfrageaufbau und Fehlerbehandlung laufen echt."""
    calls: list[dict] = []
    state = {"reply": lambda payload: _ok(GOOD_JSON)}

    def post(url, json=None, headers=None, timeout=None):
        calls.append({"payload": json, "timeout": timeout})
        return state["reply"](json)

    monkeypatch.setattr(local_llm, "is_runtime_ready", lambda: True)
    monkeypatch.setattr(local_llm, "is_model_ready", lambda *a, **k: True)
    monkeypatch.setattr(
        LocalTitleLLM,
        "_acquire_server",
        classmethod(lambda cls, path: ("http://127.0.0.1:1", "key")),
    )
    monkeypatch.setattr(local_llm._LOCAL_SESSION, "post", post)
    take_token_limit_state()
    yield state, calls
    take_token_limit_state()


def _fast_result() -> FastExtractionResult:
    return FastExtractionResult(
        metadata=PaperMetadata(source="Heuristik (Offline)"),
        needs_ai_metadata=True,
        front_matter_text="Rechnung 2026-4711 " * 200,
        non_academic_hint=True,
    )


def test_context_size_comes_from_model_catalog():
    assert context_tokens_for_model(Path("gemma-4-E2B-it-Q4_K_M.gguf")) == 8192
    assert context_tokens_for_model(Path("gemma-4-E2B-it-Q5_K_M.gguf")) == 8192
    assert context_tokens_for_model(Path("Qwen3.5-4B-Q4_K_M.gguf")) == 4096
    assert context_tokens_for_model(Path("something-else.gguf")) == local_llm.CUSTOM_MODEL_CTX_TOKENS


def test_server_is_started_with_catalog_context_and_without_prompt_cache(tmp_path, monkeypatch):
    started: list[list[str]] = []
    envs: list[dict[str, str]] = []

    def fake_popen(cmd, **kwargs):
        started.append(cmd)
        envs.append(kwargs["env"])
        raise OSError("kein echter Start im Test")

    monkeypatch.setattr(local_llm, "get_llama_server_path", lambda: tmp_path / "llama-server")
    monkeypatch.setattr(local_llm.subprocess, "Popen", fake_popen)
    model = tmp_path / "gemma-4-E2B-it-Q4_K_M.gguf"
    model.write_bytes(b"GGUF")
    assert LocalTitleLLM._ensure_server_running(model) is None
    cmd = started[0]
    assert cmd[cmd.index("-c") + 1] == "8192"
    # Der Schlüssel darf nicht in der für alle lesbaren Kommandozeile stehen
    assert "--api-key" not in cmd and envs[0]["LLAMA_API_KEY"] not in " ".join(cmd)
    assert len(envs[0]["LLAMA_API_KEY"]) >= 32
    assert envs[0]["LLAMA_ARG_CACHE_RAM"] == "0"
    assert envs[0]["PATH"] == os.environ["PATH"]


def test_normal_request_has_no_warning_and_long_timeout(fake_llm):
    _, calls = fake_llm
    meta = enrich_with_ai_stage(_fast_result(), AppSettings())
    assert meta.title == "Rechnung-Röstmarket"
    assert meta.ai_token_limit == ""
    assert not meta.has_unresolved_warnings
    assert calls[0]["timeout"] == local_llm.METADATA_TIMEOUT_SEC >= 120


def test_too_long_excerpt_is_shortened_and_reported(fake_llm):
    state, calls = fake_llm
    state["reply"] = lambda p: _too_long() if len(p["messages"][1]["content"]) > 1500 else _ok(GOOD_JSON)
    meta = enrich_with_ai_stage(_fast_result(), AppSettings())
    lengths = [len(c["payload"]["messages"][1]["content"]) for c in calls]
    assert len(lengths) >= 2 and lengths == sorted(lengths, reverse=True)
    assert meta.title == "Rechnung-Röstmarket"
    assert meta.ai_token_limit == "shortened"
    assert meta.has_unresolved_warnings


def test_context_exhausted_during_answer_is_retried(fake_llm):
    state, calls = fake_llm
    state["reply"] = lambda p: _ok('{"doc_type": "docu', "length", 12) if len(calls) == 1 else _ok(GOOD_JSON)
    assert enrich_with_ai_stage(_fast_result(), AppSettings()).ai_token_limit == "shortened"
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("reply", "max_calls"),
    [
        (_too_long, local_llm._MAX_EXCERPT_ATTEMPTS),
        (lambda: _ok('{"doc_type": "docu', "length", local_llm.METADATA_MAX_TOKENS), 1),
    ],
)
def test_no_result_because_of_limit_is_reported_as_failed(fake_llm, reply, max_calls):
    state, calls = fake_llm
    state["reply"] = lambda p: reply()
    meta = enrich_with_ai_stage(_fast_result(), AppSettings())
    assert meta.ai_token_limit == "failed"
    assert len(calls) == max_calls


def test_other_server_errors_are_not_reported_as_token_limit(fake_llm):
    state, _ = fake_llm
    state["reply"] = lambda p: _response(400, {"error": {"type": "invalid_request_error", "message": "x"}})
    assert enrich_with_ai_stage(_fast_result(), AppSettings()).ai_token_limit == ""


def test_title_limit_is_reported_and_does_not_leak_to_next_file(fake_llm):
    state, _ = fake_llm
    state["reply"] = lambda p: _too_long()
    title = "Characterization of the thermal conductivity in nanoporous silicon membranes at very low temperatures"
    result = FastExtractionResult(metadata=PaperMetadata(full_title=title, title=title), needs_ai_title=True)
    meta = enrich_with_ai_stage(result, AppSettings())
    assert meta.title and meta.title_summarized_by == "Regeln (Offline)"
    assert meta.ai_token_limit == "failed"

    state["reply"] = lambda p: _ok("Thermal conductivity of nanoporous silicon membranes")
    assert enrich_with_ai_stage(result, AppSettings()).ai_token_limit == ""


def test_title_from_title_alone_after_abstract_limit_is_not_reported_as_failed(fake_llm):
    state, calls = fake_llm
    state["reply"] = lambda p: _too_long() if len(calls) == 1 else _ok("Thermal conductivity of silicon membranes")
    title = "Characterization of the thermal conductivity in nanoporous silicon membranes at very low temperatures"
    result = FastExtractionResult(
        metadata=PaperMetadata(full_title=title, title=title, abstract="We measure heat transport. " * 20),
        needs_ai_title=True,
    )
    meta = enrich_with_ai_stage(result, AppSettings(always_summarize_from_abstract=True))
    assert len(calls) >= 2
    assert "Lokal" in meta.title_summarized_by
    assert meta.ai_token_limit == "shortened"


def test_shorten_button_in_edit_dialog_reports_limit(tmp_path, fake_llm):
    app = QApplication.instance() or QApplication([])
    assert app is not None
    state, _ = fake_llm
    state["reply"] = lambda p: _too_long()
    title = "Characterization of the thermal conductivity in nanoporous silicon membranes at very low temperatures"
    item = PaperItem(original_path=tmp_path / "a.pdf")
    item.metadata = PaperMetadata(
        year="2020", first_author="A", journal="Nature", volume="1", pages="1", title=title, full_title=title
    )
    dlg = EditPaperDialog(item, AppSettings(language="de", local_llm_enabled=True))
    assert dlg.warning_banner.isHidden()
    dlg._on_shorten_title()
    deadline = time.monotonic() + 5
    while not dlg.shorten_title_btn.isEnabled() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert "KI-Token-Limit erreicht" in dlg.warning_banner.text()
    assert not dlg.warning_banner.isHidden()
    assert item.metadata.ai_token_limit == ""  # Original bleibt bis zum Übernehmen unberührt
    dlg.close()


@pytest.mark.parametrize(("lang", "text"), [("de", "KI-Token-Limit erreicht"), ("en", "AI token limit reached")])
def test_warning_is_visible_in_table_and_edit_dialog(tmp_path, lang, text):
    app = QApplication.instance() or QApplication([])
    assert app is not None
    store = ConfigStore(config_dir=tmp_path / "cfg")
    settings = store.load_settings()
    settings.language = lang
    settings.local_llm_enabled = False
    store.save_settings(settings)
    win = MainWindow(config_store=store)
    complete = dict(year="2020", first_author="A", journal="Nature", volume="1", pages="1", title="T")

    for state in ("shortened", "failed"):
        for target, status in (("new.pdf", RenameStatus.WARNING), ("old.pdf", RenameStatus.UNCHANGED)):
            item = PaperItem(original_path=tmp_path / "old.pdf")
            item.target_filename = target
            item.metadata = PaperMetadata(**complete, ai_token_limit=state)
            win._recompute_item_status(item)
            assert item.status == status
            assert text in item.status_message

    item.target_filename = "new.pdf"
    item.status = RenameStatus.ANALYZING
    win._recompute_item_status(item)
    dlg = EditPaperDialog(item, win.settings, parent=win)
    assert not dlg.warning_banner.isHidden()
    assert text in dlg.warning_banner.text()

    # Übernehmen gilt als Prüfung durch den Nutzer: Hinweis verschwindet
    dlg._on_accept()
    item.metadata = dlg.get_result()[0]
    win._recompute_item_status(item)
    assert item.status == RenameStatus.READY
    win.close()
