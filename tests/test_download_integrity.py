"""Weiterleitungen, festgelegte KI-Runtime und geprüfte Modelldateien."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import io
from pathlib import Path
import re
import sys
import tarfile

import pytest
import requests

from renamepaper import local_llm
from renamepaper.local_llm import MODEL_CATALOG, RuntimeAsset, _stream_download, download_model

REAL_SHARED_DIR = local_llm.get_shared_models_dir  # für die Tests ersetzt, siehe conftest
URL = "https://huggingface.co/a/b/resolve/rev/datei.bin"
DATA = b"GGUF" + bytes(range(256)) * 40
SHA = hashlib.sha256(DATA).hexdigest()


class _Resp:
    def __init__(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.body = body
        self.headers = {"Content-Length": str(len(body)), **(headers or {})}

    def __enter__(self):
        return self

    def __exit__(self, *_a) -> None:
        pass

    def close(self) -> None:
        pass

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_content(self, chunk_size: int):
        for i in range(0, len(self.body), 1000):
            yield self.body[i : i + 1000]


class _Server:
    """Liefert `data` mit Range-Unterstützung; `redirects` bildet URL -> Ziel ab."""

    def __init__(self, data: bytes = DATA) -> None:
        self.data = data
        self.redirects: dict[str, str] = {}
        self.requests: list[tuple[str, str]] = []
        self.cut_after = 0

    def get(self, url, headers=None, allow_redirects=True, **_k):
        assert allow_redirects is False
        rng = (headers or {}).get("Range", "")
        self.requests.append((url, rng))
        if url in self.redirects:
            return _Resp(302, headers={"Location": self.redirects[url]})
        if rng:
            start = int(re.fullmatch(r"bytes=(\d+)-", rng).group(1))
            if start >= len(self.data):
                return _Resp(416)
            headers = {"Content-Range": f"bytes {start}-{len(self.data) - 1}/{len(self.data)}"}
            return _Resp(206, self.data[start:], headers)
        if self.cut_after:
            return _Resp(200, self.data[: self.cut_after], {"Content-Length": str(len(self.data))})
        return _Resp(200, self.data)


@pytest.fixture
def server(monkeypatch):
    srv = _Server()
    monkeypatch.setattr(local_llm.requests, "get", srv.get)
    return srv


# --- Weiterleitungen ---


@pytest.mark.parametrize(
    "chain",
    [
        ["https://evil.example.com/x"],
        ["https://evil.example.com/x", "https://cdn.hf.co/x"],
        ["https://cdn.hf.co/x", "http://cdn.hf.co/x"],
        ["https://hf.co.evil.example.com/x"],
    ],
)
def test_untrusted_redirect_is_never_requested(server, tmp_path, chain):
    for src, dst in zip([URL, *chain], chain, strict=False):
        server.redirects[src] = dst
    with pytest.raises(ValueError):
        _stream_download(URL, tmp_path / "datei")
    assert not any("evil" in url or url.startswith("http:") for url, _ in server.requests)
    assert list(tmp_path.iterdir()) == []


def test_trusted_and_relative_redirects_work(server, tmp_path):
    server.redirects = {URL: "/a/b/weiter", "https://huggingface.co/a/b/weiter": "https://us.aws.cdn.hf.co/x?sig=1"}
    assert _stream_download(URL, tmp_path / "datei").read_bytes() == DATA


def test_redirect_loop_ends(server, tmp_path):
    server.redirects = {URL: URL}
    with pytest.raises(RuntimeError, match="Too many redirects"):
        _stream_download(URL, tmp_path / "datei")


# --- Modelldateien ---


def _get(dest: Path) -> Path:
    return _stream_download(URL, dest, expected_size=len(DATA), expected_sha256=SHA)


def test_resume_continues_matching_part(server, tmp_path):
    (tmp_path / "datei.part").write_bytes(DATA[:5000])
    assert _get(tmp_path / "datei").read_bytes() == DATA
    assert server.requests == [(URL, "bytes=5000-")]


@pytest.mark.parametrize("old", [b"ALT" * 1000, b"ALT" * 9000], ids=["kleiner", "groesser"])
def test_part_of_another_version_restarts_from_scratch(server, tmp_path, old):
    (tmp_path / "datei.part").write_bytes(old)
    assert _get(tmp_path / "datei").read_bytes() == DATA
    assert server.requests[-1] == (URL, "")
    assert [p.name for p in tmp_path.iterdir()] == ["datei"]


def test_http_416_without_known_size_restarts(server, tmp_path):
    (tmp_path / "datei.part").write_bytes(b"x" * (len(DATA) + 5))
    assert _stream_download(URL, tmp_path / "datei").read_bytes() == DATA


def test_complete_part_is_verified_without_request(server, tmp_path):
    (tmp_path / "datei.part").write_bytes(DATA)
    assert _get(tmp_path / "datei").read_bytes() == DATA
    assert server.requests == []


def test_changed_or_short_file_on_server_is_rejected(server, tmp_path):
    for data in (DATA[:-1] + b"!", DATA[:-1000]):
        server.data = data
        with pytest.raises(RuntimeError):
            _get(tmp_path / "datei")
        assert not (tmp_path / "datei").exists()


def test_dropped_connection_keeps_part_for_resume(server, tmp_path):
    server.cut_after = 3000
    with pytest.raises(RuntimeError, match="Connection lost"):
        _get(tmp_path / "datei")
    assert (tmp_path / "datei.part").stat().st_size == 3000
    assert _get(tmp_path / "datei").read_bytes() == DATA


def test_catalog_is_pinned():
    for spec in MODEL_CATALOG.values():
        assert re.search(r"/resolve/[0-9a-f]{40}/", spec.download_url)
        assert re.fullmatch(r"[0-9a-f]{64}", spec.sha256)
        assert spec.download_size > spec.min_valid_bytes
    for asset in local_llm._RUNTIME_ASSETS.values():
        assert re.fullmatch(r"[0-9a-f]{64}", asset.sha256) and asset.tag in asset.filename
        local_llm._validate_download_url(asset.url)


# --- KI-Runtime ---

needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="Shell-Skript als Ersatz-Runtime")


def _archive(exit_code: int = 0, folder: str = "llama-b2") -> bytes:
    buf = io.BytesIO()
    script = f"#!/bin/sh\necho version b2\nexit {exit_code}\n".encode()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in (("llama-server", script), ("libx.so", b"lib")):
            info = tarfile.TarInfo(f"{folder}/{name}")
            info.size = len(data)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture
def runtime(server, monkeypatch, tmp_path):
    rt_dir = tmp_path / "runtime"
    rt_dir.mkdir()
    monkeypatch.setattr(local_llm, "get_runtime_dir", lambda: rt_dir)
    monkeypatch.setattr(local_llm.shutil, "which", lambda _n: None)

    def provide(data: bytes, sha: str = "") -> None:
        server.data = data
        asset = RuntimeAsset("b2", "llama-b2-bin.tar.gz", sha or hashlib.sha256(data).hexdigest())
        monkeypatch.setattr(local_llm, "get_runtime_asset", lambda: asset)

    provide(_archive())
    return rt_dir, provide


def _old_version(rt_dir: Path, exit_code: int = 0) -> Path:
    exe = rt_dir / "llama-b1" / "llama-server"
    exe.parent.mkdir()
    exe.write_text(f"#!/bin/sh\nexit {exit_code}\n")
    exe.chmod(0o755)
    return exe


@needs_posix
def test_runtime_is_installed_and_replaces_old_version(runtime, server):
    rt_dir, _ = runtime
    _old_version(rt_dir)
    assert local_llm.is_runtime_ready() and not local_llm.is_runtime_current()
    exe = local_llm.download_llama_runtime()
    assert exe == rt_dir / "llama-b2" / "llama-server"
    assert local_llm.is_runtime_current()
    assert [p.name for p in rt_dir.iterdir()] == ["llama-b2"]
    server.requests.clear()
    assert local_llm.download_llama_runtime() == exe
    assert server.requests == []


@needs_posix
@pytest.mark.parametrize("problem", ["pruefsumme", "startet_nicht"])
def test_bad_runtime_is_rejected(runtime, problem):
    rt_dir, provide = runtime
    provide(_archive(), "0" * 64) if problem == "pruefsumme" else provide(_archive(exit_code=1))
    with pytest.raises(RuntimeError):
        local_llm.download_llama_runtime()
    assert list(rt_dir.iterdir()) == []
    # Eine lauffähige ältere Version bleibt dagegen in Gebrauch
    old = _old_version(rt_dir)
    assert local_llm.download_llama_runtime() == old
    assert local_llm.is_runtime_ready()


@needs_posix
def test_empty_or_broken_binary_is_not_ready_and_gets_repaired(runtime):
    rt_dir, _ = runtime
    exe = rt_dir / "llama-b2" / "llama-server"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    exe.chmod(0o755)
    assert not local_llm.is_runtime_ready()
    exe.write_text("#!/bin/sh\nexit 127\n")
    assert not local_llm.is_runtime_ready()
    local_llm.download_llama_runtime()
    assert local_llm.is_runtime_current()


@needs_posix
def test_unfinished_download_is_not_used(runtime):
    rt_dir, _ = runtime
    exe = rt_dir / ".neu-abc" / "llama-server"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    assert local_llm.get_llama_server_path() is None


# ── Gemeinsamer Modellordner ─────────────────────────────────────────────────


@pytest.fixture
def folders(monkeypatch, tmp_path):
    """(gemeinsamer Ordner, Ordner früherer Versionen)"""
    monkeypatch.setattr(local_llm, "get_config_dir", lambda: tmp_path / "renamepaper")
    earlier = tmp_path / "renamepaper" / "models"
    for folder in (local_llm.get_shared_models_dir(), earlier):
        folder.mkdir(parents=True)
    return local_llm.get_shared_models_dir(), earlier


def test_model_is_downloaded_into_the_shared_folder(server, monkeypatch, tmp_path):
    monkeypatch.setattr(local_llm, "get_config_dir", lambda: tmp_path / "renamepaper")
    spec = replace(MODEL_CATALOG["qwen3.5-4b"], download_url=URL, download_size=len(DATA), sha256=SHA, min_valid_bytes=100)
    monkeypatch.setitem(MODEL_CATALOG, "qwen3.5-4b", spec)
    path = download_model(model_key="qwen3.5-4b")
    assert path == local_llm.get_shared_models_dir() / spec.filename and path.read_bytes() == DATA
    download_model(model_key="qwen3.5-4b")
    assert len(server.requests) == 1
    rest = path.with_name(f"{path.name}.part")  # abgebrochen, während Healthpy dieselbe Datei lud
    rest.write_bytes(DATA[:10])
    download_model(model_key="qwen3.5-4b")
    assert not rest.exists()


@pytest.mark.parametrize(("files", "expected"), [
    ((), "shared"),
    (("shared",), "shared"),
    (("earlier",), "earlier"),
    (("earlier.part",), "earlier"),
    (("shared", "earlier"), "shared"),
    (("shared", "earlier.part"), "shared"),
])
def test_models_of_earlier_versions_are_still_used(folders, files, expected):
    name = MODEL_CATALOG["gemma-4-e2b"].filename
    places = {"shared": folders[0] / name, "earlier": folders[1] / name, "earlier.part": folders[1] / f"{name}.part"}
    for file in files:
        places[file].write_bytes(b"GGUF")
    assert local_llm.get_default_model_path("gemma-4-e2b") == places[expected]


def test_only_our_own_models_count_as_such(folders, tmp_path):
    shared, earlier = folders
    name = MODEL_CATALOG["gemma-4-e2b"].filename
    assert local_llm.is_app_model_file(shared / name)
    assert local_llm.is_app_model_file(earlier / "Qwen3.5-2B-Q4_K_M.gguf")
    assert not local_llm.is_app_model_file(shared / "anderes-programm.gguf")
    assert not local_llm.is_app_model_file(tmp_path / name)


@pytest.mark.parametrize("folder", [0, 1])
def test_healthpy_uses_the_file_in_both_folders(folders, folder):
    qwen = folders[folder] / MODEL_CATALOG["qwen3.5-4b"].filename
    assert not local_llm.is_used_by_healthpy(qwen)
    (folders[0] / local_llm.HEALTHPY_VISION_FILENAME).write_bytes(b"GGUF")
    assert local_llm.is_used_by_healthpy(qwen)
    assert not local_llm.is_used_by_healthpy(qwen.with_name(MODEL_CATALOG["gemma-4-e2b"].filename))


@pytest.mark.parametrize("same_file", [True, False])
def test_healthpy_was_faster_and_has_the_file_open(server, monkeypatch, tmp_path, same_file):
    """Unter Windows lässt sich eine geöffnete Datei nicht ersetzen."""
    dest = tmp_path / "datei.bin"
    dest.write_bytes(DATA if same_file else b"etwas anderes")

    def refuse(*_a):
        raise PermissionError(13, "Zugriff verweigert")

    monkeypatch.setattr(Path, "replace", refuse)
    if same_file:
        assert _stream_download(URL, dest, expected_size=len(DATA), expected_sha256=SHA) == dest
        assert not list(tmp_path.glob("*.part"))
    else:
        with pytest.raises(PermissionError):
            _stream_download(URL, dest, expected_size=len(DATA), expected_sha256=SHA)


def test_where_the_shared_folder_is(monkeypatch, tmp_path):
    """Derselbe Ordner wie in Healthpy (own_model.models_dir)."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert REAL_SHARED_DIR() == tmp_path / "models"
    monkeypatch.delenv("XDG_DATA_HOME")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert REAL_SHARED_DIR() == tmp_path / ".local" / "share" / "models"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert REAL_SHARED_DIR() == tmp_path / "models"
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert REAL_SHARED_DIR() == tmp_path / "Library" / "Application Support" / "models"


def test_both_programs_name_the_same_file():
    """Healthpy sucht genau nach diesem Namen und dieser Prüfsumme (own_model.WEIGHTS)."""
    spec = MODEL_CATALOG["qwen3.5-4b"]
    assert spec.filename == "Qwen3.5-4B-Q4_K_M.gguf"
    assert spec.sha256 == "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4"
