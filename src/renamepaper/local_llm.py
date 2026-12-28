"""Integriertes lokales Sprachmodell (GGUF) über offizielle llama.cpp Runtime (Windows, Linux & macOS).

Nutzt die offiziellen vorgebauten llama.cpp-Binaries mit automatischer Hardware-Erkennung
(SSE4.2 / AVX2 / Alder Lake / AVX-512 / ARM64 / Apple Silicon Metal) als gekapselten Hintergrundprozess
auf 127.0.0.1 – ohne Ollama und ohne C++-Compiler.
"""

from __future__ import annotations

import atexit
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any
from urllib.parse import urljoin, urlparse
import zipfile

import requests

from . import __version__
from .applog import describe_error, log
from .config import get_config_dir, get_shared_models_dir
from .errors import UserError
from .models import normalize_document_date
from .resources import read_memory_mb
from . import child_guard

_USER_AGENT = f"ReNamePaper/{__version__}"
_TRUSTED_DOWNLOAD_HOSTS: tuple[str, ...] = (
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "huggingface.co",
    "hf.co",
)
_TRUSTED_DOWNLOAD_SUFFIXES: tuple[str, ...] = (
    ".githubusercontent.com",
    ".huggingface.co",
    ".hf.co",
)
_GGUF_MAGIC = b"GGUF"

# Eigene HTTP-Session ohne Proxy-Umgebungsvariablen fuer reine 127.0.0.1-Aufrufe
_LOCAL_SESSION = requests.Session()
_LOCAL_SESSION.trust_env = False

@dataclass(frozen=True)
class ModelSpec:
    """Beschreibung eines unterstützten lokalen GGUF-Modells."""

    key: str
    short_name: str
    display_name: str
    filename: str
    download_url: str
    repo_url: str
    size_hint_de: str
    size_hint_en: str
    min_valid_bytes: int
    download_size: int  # Größe und SHA-256 der Datei in der festen Revision aus download_url
    sha256: str
    min_free_ram_mb: float
    ctx_tokens: int


DEFAULT_MODEL_KEY = "gemma-4-e2b"
HEALTHPY_VISION_FILENAME = "Qwen3.5-4B-mmproj-F16.gguf"  # lädt nur Healthpy

MODEL_CATALOG: dict[str, ModelSpec] = {
    "gemma-4-e2b": ModelSpec(
        key="gemma-4-e2b",
        short_name="Gemma 4 E2B",
        display_name="Gemma 4 E2B (Q4_K_M)",
        filename="gemma-4-E2B-it-Q4_K_M.gguf",
        download_url="https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/resolve/0314792d7f1f7e229411f620751375812bb9faf2/gemma-4-E2B-it-Q4_K_M.gguf",
        repo_url="https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF",
        size_hint_de="~3,1 GB",
        size_hint_en="~3.1 GB",
        min_valid_bytes=2_500_000_000,
        download_size=3_106_738_272,
        sha256="740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8",
        # Gemessen: ~1,3 GB fest belegt; mit 2,4 GB noch ohne Zeitverlust (Rest liest das System bei Bedarf nach)
        min_free_ram_mb=2800.0,
        # Gemessen: 8192 statt 1536 Tokens kosten nur rund 40 MB RAM zusätzlich
        ctx_tokens=8192,
    ),
    "qwen3.5-4b": ModelSpec(
        key="qwen3.5-4b",
        short_name="Qwen3.5-4B",
        display_name="Qwen3.5-4B (Q4_K_M)",
        filename="Qwen3.5-4B-Q4_K_M.gguf",
        download_url="https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/e87f176479d0855a907a41277aca2f8ee7a09523/Qwen3.5-4B-Q4_K_M.gguf",
        repo_url="https://huggingface.co/unsloth/Qwen3.5-4B-GGUF",
        size_hint_de="~2,7 GB",
        size_hint_en="~2.7 GB",
        min_valid_bytes=2_000_000_000,
        download_size=2_740_937_888,
        sha256="00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4",
        # Gemessen: ~1,7 GB fest belegt; mit 3,4 GB ohne Zeitverlust, mit 2,4 GB kommt keine Antwort mehr
        min_free_ram_mb=3800.0,
        # Reicht für den längsten Auszug (2800 Zeichen, gemessen bis 3412 Tokens); rund 80 MB mehr RAM als mit 1536
        ctx_tokens=4096,
    ),
}

# Eigene GGUF-Dateien: nur offensichtlich unvollständige Dateien ablehnen, unabhängig vom Standardmodell
CUSTOM_MODEL_MIN_VALID_BYTES = 50_000_000
# Kontext für eigene GGUF-Dateien, deren RAM-Bedarf unbekannt ist
CUSTOM_MODEL_CTX_TOKENS = 1536

METADATA_MAX_TOKENS = 220
# Lange Prompts (~3500 Tokens) brauchen auf langsameren CPUs deutlich über 30 s
METADATA_TIMEOUT_SEC = 120.0
# Passt der PDF-Auszug nicht in den Kontext, wird er schrittweise auf 60 % gekürzt
_EXCERPT_SHRINK_FACTOR = 0.6
_MAX_EXCERPT_ATTEMPTS = 5

# Token-Limit-Zustände (PaperMetadata.ai_token_limit)
TOKEN_LIMIT_SHORTENED = "shortened"  # KI-Ergebnis vorhanden, aber nur aus gekürztem PDF-Text
TOKEN_LIMIT_FAILED = "failed"  # KI-Ergebnis fehlt (ganz oder teilweise) wegen Token-Limit


@dataclass(frozen=True)
class RuntimeAsset:
    """Festgelegtes llama.cpp-Release für eine Plattform."""

    tag: str
    filename: str
    sha256: str

    @property
    def url(self) -> str:
        return f"https://github.com/ggml-org/llama.cpp/releases/download/{self.tag}/{self.filename}"


# Getestete Version. Beim Wechsel Tag und Prüfsummen (Feld "digest" der GitHub-Release-API) gemeinsam ändern;
# bestehende Installationen werden dann in den Einstellungen des Launchers (run.sh) oder beim nächsten Modell-Download ersetzt.
_RUNTIME_ASSETS: dict[tuple[str, str], RuntimeAsset] = {
    ("win32", "x64"): RuntimeAsset(
        "b13662",
        "llama-b13662-bin-win-cpu-x64.zip",
        "04cafc9d3b4950b7f1e35643e9db30cdc6d2abea959a29a7a0c5348f91fc17b1",
    ),
    ("win32", "arm64"): RuntimeAsset(
        "b13662",
        "llama-b13662-bin-win-cpu-arm64.zip",
        "fba99457b1a99807d520ee96bb1a621948ca4b8ffa1c95cade8c88fc7e739cfb",
    ),
    ("linux", "x64"): RuntimeAsset(
        "b13662",
        "llama-b13662-bin-ubuntu-x64.tar.gz",
        "45dd694302f026b8ef0002860d18443017ad41565ec56b6532d13ce314eec745",
    ),
    ("linux", "arm64"): RuntimeAsset(
        "b13662",
        "llama-b13662-bin-ubuntu-arm64.tar.gz",
        "41200fc98b8580b0de797cada4ae8329dde73c3ecc38cb1e7374052965fcae9a",
    ),
    ("darwin", "arm64"): RuntimeAsset(
        "b13662",
        "llama-b13662-bin-macos-arm64.tar.gz",
        "05243ecfffeabc37a9f8c575a5e32cf8f41ed97b32063781501981fb2eac3c52",
    ),
    # Neuere Releases enthalten keine Version für Intel-Macs mehr
    ("darwin", "x64"): RuntimeAsset(
        "b13099",
        "llama-b13099-bin-macos-x64.tar.gz",
        "d0ebccc03d34ceca92661036e6428cf2bbf377b26fe9dc6478a0990a19a0d900",
    ),
}
_MAX_REDIRECTS = 5
_SERVER_START_TIMEOUT_SEC = 30.0


def normalize_model_key(model_key: str | None) -> str:
    k = (model_key or DEFAULT_MODEL_KEY).strip().lower()
    return k if k in MODEL_CATALOG else DEFAULT_MODEL_KEY


def get_model_spec(model_key: str | None = None) -> ModelSpec:
    return MODEL_CATALOG[normalize_model_key(model_key)]


def _match_catalog_spec(filename: str) -> ModelSpec | None:
    """Ordnet einen Dateinamen einem Katalogmodell zu (auch bei anderer Quantisierung, z. B. Q5_K_M)."""
    low = filename.lower()
    for spec in MODEL_CATALOG.values():
        if spec.filename.lower().removesuffix("-q4_k_m.gguf") in low:
            return spec
    return None


def context_tokens_for_model(model_path: Path) -> int:
    """Kontextfenster in Tokens für die angegebene GGUF-Datei."""
    spec = _match_catalog_spec(model_path.name)
    return spec.ctx_tokens if spec is not None else CUSTOM_MODEL_CTX_TOKENS


def required_free_ram_mb(custom_path: str = "", model_key: str = DEFAULT_MODEL_KEY) -> float:
    """Freier RAM, ab dem das aktive Modell starten darf (bei eigenen GGUF-Dateien aus der Dateigröße)."""
    spec = get_model_spec(model_key)
    if not (custom_path and custom_path.strip()):
        return spec.min_free_ram_mb
    try:
        size = Path(custom_path.strip()).stat().st_size
    except OSError:
        return spec.min_free_ram_mb
    for known in MODEL_CATALOG.values():
        if size == known.download_size:
            return known.min_free_ram_mb
    # Modelldatei, ein Viertel für umsortierte Gewichte und 500 MB für Kontext und Rechenpuffer
    return size / 1_048_576 * 1.25 + 500.0


def ram_shortage(custom_path: str = "", model_key: str = DEFAULT_MODEL_KEY) -> tuple[float, float] | None:
    """(freier, nötiger) RAM in MB, wenn das Modell jetzt nicht starten sollte.

    None, wenn der RAM reicht oder das Modell gar nicht installiert ist.
    """
    if LocalTitleLLM.is_loaded() or get_llama_server_path() is None or not is_model_ready(custom_path, model_key):
        return None
    free = read_memory_mb()[0]
    needed = required_free_ram_mb(custom_path, model_key)
    return (free, needed) if free < needed else None


def infer_model_short_name(custom_path: str = "", model_key: str = DEFAULT_MODEL_KEY) -> str:
    """Ermittelt einen kompakten Anzeigenamen für das aktuell aktive lokale KI-Modell."""
    if custom_path and custom_path.strip():
        stem = Path(custom_path.strip()).stem
        spec = _match_catalog_spec(stem)
        if spec is not None:
            return spec.short_name
        clean = re.sub(r"[-_]?Q\d[_A-Z0-9]*$", "", stem, flags=re.I).strip("-_ ")
        return (clean[:22] or "Local LLM")
    return get_model_spec(model_key).short_name


def get_default_model_path(model_key: str = DEFAULT_MODEL_KEY) -> Path:
    """Standard-Speicherpfad für das gewählte lokale GGUF-Modell.

    Frühere Versionen haben in den App-Ordner geladen; was dort (auch erst teilweise) liegt, wird weiter benutzt.
    """
    filename = get_model_spec(model_key).filename
    shared = get_shared_models_dir() / filename
    earlier = get_config_dir() / "models" / filename
    if not shared.is_file() and (earlier.is_file() or earlier.with_name(f"{filename}.part").is_file()):
        return earlier
    return shared


def is_app_model_file(path: Path) -> bool:
    """True für Modelle dieser App. Alles andere im gemeinsamen Ordner gehört anderen Programmen oder dem Nutzer."""
    try:
        folder = path.resolve().parent
        if folder == (get_config_dir() / "models").resolve():
            return True
        names = {spec.filename for spec in MODEL_CATALOG.values()}
        return folder == get_shared_models_dir().resolve() and path.name in names
    except OSError:
        return False


def is_used_by_healthpy(path: Path) -> bool:
    """True, wenn auch Healthpy mit dieser Datei arbeitet (dann liegt sein Bildteil im gemeinsamen Ordner)."""
    vision = get_shared_models_dir() / HEALTHPY_VISION_FILENAME
    return path.name == MODEL_CATALOG["qwen3.5-4b"].filename and vision.is_file()


def get_runtime_dir() -> Path:
    """Speicherordner für die offizielle lokale llama.cpp-Engine."""
    rt_dir = get_config_dir() / "runtime"
    rt_dir.mkdir(parents=True, exist_ok=True)
    return rt_dir


def resolve_model_path(custom_path: str = "", model_key: str = DEFAULT_MODEL_KEY) -> Path:
    """Gibt den aktiven Modellpfad zurück (nutzerdefinierte GGUF oder gewähltes Preset-Modell)."""
    if custom_path and custom_path.strip():
        return Path(custom_path.strip())
    return get_default_model_path(model_key)


def _server_exe_name() -> str:
    return "llama-server.exe" if sys.platform == "win32" else "llama-server"


def get_runtime_asset() -> RuntimeAsset | None:
    """Das für dieses System festgelegte llama.cpp-Release (None: Plattform nicht unterstützt)."""
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(platform.machine().lower())
    system = "linux" if sys.platform.startswith("linux") else sys.platform
    return _RUNTIME_ASSETS.get((system, arch)) if arch else None


def _pinned_server_path() -> Path | None:
    asset = get_runtime_asset()
    return get_runtime_dir() / f"llama-{asset.tag}" / _server_exe_name() if asset else None


def get_llama_server_path() -> Path | None:
    """Sucht llama-server: festgelegte Version, dann eine ältere im App-Ordner, zuletzt im PATH."""
    pinned = _pinned_server_path()
    if pinned is not None and pinned.is_file():
        return pinned
    rt_dir = get_runtime_dir()
    try:
        for found in sorted(rt_dir.rglob(_server_exe_name())):
            # Ordner mit Punkt sind unfertig entpackte Downloads
            if found.is_file() and not found.relative_to(rt_dir).parts[0].startswith("."):
                return found
    except OSError:
        pass

    in_path = shutil.which(_server_exe_name())
    return Path(in_path) if in_path else None


def _server_env(server_exe: Path) -> dict[str, str]:
    """Umgebung, in der llama-server seine mitgelieferten Bibliotheken findet."""
    env = os.environ.copy()
    if sys.platform != "win32":
        key = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
        env[key] = ":".join(p for p in (str(server_exe.parent), env.get(key, "")) if p)
    return env


# Ergebnis der Startprüfung je Datei (Pfad, Änderungszeit, Größe)
_runnable_cache: dict[tuple[str, int, int], bool] = {}


def _runnable_key(server_exe: Path) -> tuple[str, int, int] | None:
    try:
        info = server_exe.stat()
    except OSError:
        return None
    return str(server_exe), info.st_mtime_ns, info.st_size


def _is_runnable(server_exe: Path) -> bool:
    """Prüft einmal je Datei, ob `llama-server --version` läuft (unvollständige oder fremde Dateien fallen auf)."""
    key = _runnable_key(server_exe)
    if key is None:
        return False
    if key not in _runnable_cache:
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            res = subprocess.run(
                [str(server_exe), "--version"],
                cwd=str(server_exe.parent),
                env=_server_env(server_exe),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
                **kwargs,
            )
        except subprocess.TimeoutExpired:
            log.warning("KI-Runtime antwortet nicht: %s", server_exe)
            return False  # Kann an hoher Last liegen, daher nicht merken
        except OSError as exc:
            log.warning("KI-Runtime nicht ausführbar: %s", describe_error(exc))
            _runnable_cache[key] = False
        else:
            if res.returncode != 0:
                tail = (res.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
                log.warning("KI-Runtime startet nicht (Exit %s): %s", res.returncode, tail)
            _runnable_cache[key] = res.returncode == 0
    return _runnable_cache[key]


def is_runtime_ready() -> bool:
    """Prüft, ob eine lauffähige llama-server-Binary vorhanden ist."""
    exe = get_llama_server_path()
    return exe is not None and _is_runnable(exe)


def runtime_ready_if_known() -> bool | None:
    """Wie is_runtime_ready, startet aber nichts: None, solange die Prüfung (bis 10 s) noch aussteht."""
    exe = get_llama_server_path()
    key = _runnable_key(exe) if exe is not None else None
    return _runnable_cache.get(key) if key is not None else False


def is_runtime_current() -> bool:
    """Prüft, ob genau die festgelegte Version installiert und lauffähig ist."""
    pinned = _pinned_server_path()
    return pinned is not None and pinned.is_file() and _is_runnable(pinned)


def _has_gguf_magic(path: Path) -> bool:
    """Prüft die GGUF-Dateisignatur (ersten 4 Bytes == b'GGUF')."""
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == _GGUF_MAGIC
    except OSError:
        return False


def is_model_ready(custom_path: str = "", model_key: str = DEFAULT_MODEL_KEY) -> bool:
    """Prüft, ob die GGUF-Modelldatei vorhanden, groß genug und eine gültige GGUF-Datei ist."""
    path = resolve_model_path(custom_path, model_key)
    min_bytes = CUSTOM_MODEL_MIN_VALID_BYTES if (custom_path and custom_path.strip()) else get_model_spec(model_key).min_valid_bytes
    try:
        return path.is_file() and path.stat().st_size >= min_bytes and _has_gguf_magic(path)
    except OSError:
        return False


def get_model_size_mb(custom_path: str = "", model_key: str = DEFAULT_MODEL_KEY) -> float:
    path = resolve_model_path(custom_path, model_key)
    try:
        if path.is_file():
            return path.stat().st_size / (1024 * 1024)
    except OSError:
        pass
    return 0.0


def _validate_download_url(url: str) -> None:
    """Erzwingt HTTPS und prüft, ob die Ziel-URL auf einer vertrauenswürdigen Quelle liegt."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        raise ValueError(f"Unsichere Download-URL abgelehnt (nur HTTPS erlaubt): {url}")
    if host in _TRUSTED_DOWNLOAD_HOSTS or any(host.endswith(suf) for suf in _TRUSTED_DOWNLOAD_SUFFIXES):
        return
    raise ValueError(f"Nicht vertrauenswürdige Download-Domain abgelehnt: {host}")


def _verify_file_sha256(path: Path, expected_hex: str) -> None:
    """Prüft die SHA-256-Prüfsumme einer heruntergeladenen Datei."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 512), b""):
            h.update(chunk)
    actual = h.hexdigest().lower()
    if actual != expected_hex.lower():
        raise _StalePartError(
            de=f"SHA-256-Prüfsumme stimmt nicht überein (erwartet {expected_hex[:12]}…, erhalten {actual[:12]}…).",
            en=f"SHA-256 checksum mismatch (expected {expected_hex[:12]}…, got {actual[:12]}…).",
        )


def _safe_extract_zip(zf: zipfile.ZipFile, dest_dir: Path) -> None:
    """Entpackt ein ZIP-Archiv sicher mit Schutz vor Path-Traversal (Zip Slip)."""
    root = dest_dir.resolve()
    for info in zf.infolist():
        member_name = info.filename
        if not member_name or member_name.endswith("/"):
            continue
        # Symlinks in ZIP-Archiven (Unix-Mode 0o120000) nicht blind entpacken
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise RuntimeError(f"Unsicherer Symlink im ZIP-Archiv abgelehnt: {member_name}")
        rel = Path(member_name)
        if rel.is_absolute() or ".." in rel.parts:
            raise RuntimeError(f"Unsicherer Archivpfad abgelehnt (Zip Slip): {member_name}")
        target = (root / rel).resolve()
        if not target.is_relative_to(root):
            raise RuntimeError(f"Archivpfad verlässt Zielordner: {member_name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info, "r") as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst, length=1024 * 256)


def _safe_extract_tar(tf: tarfile.TarFile, dest_dir: Path) -> None:
    """Entpackt ein TAR.GZ-Archiv sicher mit Schutz vor Path-Traversal, Symlink-Ausbruch und Gerätedateien."""
    root = dest_dir.resolve()
    members = tf.getmembers()
    for member in members:
        if member.isdev() or member.isfifo():
            raise RuntimeError(f"Unzulässiger Archiv-Eintrag abgelehnt: {member.name}")
        rel = Path(member.name)
        if rel.is_absolute() or ".." in rel.parts:
            raise RuntimeError(f"Unsicherer Archivpfad abgelehnt: {member.name}")
        target = (root / rel).resolve()
        if not target.is_relative_to(root):
            raise RuntimeError(f"Archivpfad verlässt Zielordner: {member.name}")
        if member.issym() or member.islnk():
            link_path = Path(member.linkname)
            if link_path.is_absolute():
                raise RuntimeError(f"Absoluter Link im Archiv abgelehnt: {member.name} -> {member.linkname}")
            resolved_link = (target.parent / link_path).resolve()
            if not resolved_link.is_relative_to(root):
                raise RuntimeError(f"Link verlässt Zielordner: {member.name} -> {member.linkname}")
    try:
        tf.extractall(root, members=members, filter="data")
    except TypeError:
        # Python 3.11 ohne filter-Parameter: alle Member wurden oben bereits strikt validiert
        tf.extractall(root, members=members)


def _open_download(url: str, headers: dict[str, str]) -> requests.Response:
    """Öffnet einen Download und prüft jede Station der Weiterleitungskette, bevor sie abgerufen wird."""
    for _ in range(_MAX_REDIRECTS + 1):
        _validate_download_url(url)
        resp = requests.get(url, headers=headers, stream=True, allow_redirects=False, timeout=30)
        location = resp.headers.get("Location")
        if resp.status_code not in (301, 302, 303, 307, 308) or not location:
            return resp
        resp.close()
        url = urljoin(url, location)
    raise UserError(de="Zu viele Weiterleitungen beim Download.", en="Too many redirects during the download.")


def _resume_offset(resp: requests.Response, wanted: int, expected_size: int) -> int:
    """Position, an der die Antwort die Teildatei fortsetzt (0: von vorn beginnen)."""
    if resp.status_code != 206 or wanted <= 0:
        return 0
    m = re.fullmatch(r"bytes (\d+)-\d+/(\d+|\*)", resp.headers.get("Content-Range", "").strip())
    if m and int(m.group(1)) == wanted and (not expected_size or m.group(2) in ("*", str(expected_size))):
        return wanted
    raise _StalePartError(
        de="Die Datei auf dem Server passt nicht zur Teildatei.", en="The file on the server does not match the partial file."
    )


class _StalePartError(UserError):
    """Teildatei passt nicht zur Datei auf dem Server; der Download muss von vorn beginnen."""


def _stream_download(
    url: str,
    dest: Path,
    *,
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    resume: bool = True,
    expected_size: int = 0,
    expected_sha256: str = "",
) -> Path:
    """Lädt eine Datei über eine .part-Datei und übernimmt sie erst nach Prüfung von Größe und Prüfsumme.

    Passt eine fortgesetzte Teildatei nicht (z. B. aus einer älteren Version), beginnt der Download einmal neu.
    """
    part_path = dest.with_suffix(dest.suffix + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not resume:
        part_path.unlink(missing_ok=True)
    resumed = part_path.is_file() and part_path.stat().st_size > 0
    try:
        _fetch_part(url, part_path, progress_callback, cancel_check, expected_size)
        _check_part(part_path, expected_size, expected_sha256)
    except _StalePartError as exc:
        part_path.unlink(missing_ok=True)
        if not resumed:
            raise
        log.warning("Download beginnt neu: %s", exc)
        _fetch_part(url, part_path, progress_callback, cancel_check, expected_size)
        try:
            _check_part(part_path, expected_size, expected_sha256)
        except _StalePartError:
            part_path.unlink(missing_ok=True)
            raise
    try:
        part_path.replace(dest)
    except PermissionError:  # Windows: Healthpy hat die Datei inzwischen geladen und benutzt sie
        if not (expected_size and dest.is_file() and dest.stat().st_size == expected_size):
            raise
        part_path.unlink(missing_ok=True)
    return dest


def _check_part(part_path: Path, expected_size: int, expected_sha256: str) -> None:
    size = part_path.stat().st_size
    if expected_size and size != expected_size:
        raise _StalePartError(
            de=f"Download hat die falsche Größe ({size} statt {expected_size} Bytes).",
            en=f"The download has the wrong size ({size} instead of {expected_size} bytes).",
        )
    if expected_sha256:
        _verify_file_sha256(part_path, expected_sha256)


def _fetch_part(
    url: str,
    part_path: Path,
    progress_callback: Callable[[int, int], None] | None,
    cancel_check: Callable[[], bool] | None,
    expected_size: int,
) -> None:
    """Lädt die Datei vollständig in die Teildatei bzw. setzt sie fort."""
    existing = part_path.stat().st_size if part_path.is_file() else 0
    if expected_size and existing >= expected_size:
        return  # Schon vollständig (oder zu groß): entscheidet die Prüfung danach
    headers = {"User-Agent": _USER_AGENT}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"

    with _open_download(url, headers) as resp:
        if resp.status_code == 416 and existing > 0:
            # Ohne bekannte Größe ist nicht erkennbar, ob die Teildatei vollständig ist
            raise _StalePartError(
                de="Die Teildatei ist nicht kleiner als die Datei auf dem Server.",
                en="The partial file is not smaller than the file on the server.",
            )
        resp.raise_for_status()
        downloaded = _resume_offset(resp, existing, expected_size)
        content_len = int(resp.headers.get("Content-Length") or 0)
        total_bytes = expected_size or (downloaded + content_len if content_len > 0 else 0)
        with open(part_path, "ab" if downloaded else "wb") as fh:
            if progress_callback and total_bytes > 0:
                progress_callback(downloaded, total_bytes)
            # Kleine Blöcke, damit ein Abbruch auch bei langsamer Verbindung schnell greift
            for chunk in resp.iter_content(chunk_size=1024 * 128):
                if cancel_check and cancel_check():
                    raise InterruptedError("Download wurde abgebrochen.")
                if not chunk:
                    continue
                fh.write(chunk)
                downloaded += len(chunk)
                if progress_callback:
                    progress_callback(downloaded, total_bytes)
    if total_bytes and downloaded < total_bytes:
        # Teildatei bleibt liegen und wird beim nächsten Versuch fortgesetzt
        raise UserError(
            de=f"Verbindung abgebrochen ({downloaded} von {total_bytes} Bytes geladen).",
            en=f"Connection lost ({downloaded} of {total_bytes} bytes downloaded).",
        )


def download_llama_runtime(
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> Path:
    """Installiert die festgelegte llama.cpp-Runtime (~25 MB) oder ersetzt eine ältere oder defekte.

    Scheitert nur die Aktualisierung (z. B. ohne Internet), bleibt eine lauffähige ältere Version in Gebrauch.
    """
    pinned = _pinned_server_path()
    if pinned is not None and is_runtime_current():
        return pinned
    try:
        asset = get_runtime_asset()
        if asset is None or pinned is None:
            system = f"{sys.platform}, {platform.machine()}"
            raise UserError(
                de=f"Für dieses System gibt es keine KI-Runtime ({system}).",
                en=f"There is no AI engine for this system ({system}).",
            )
        return _install_runtime(asset, pinned, progress_callback, cancel_check)
    except InterruptedError:
        raise
    except Exception as exc:
        existing = get_llama_server_path()
        if existing is None or not _is_runnable(existing):
            raise
        log.warning("KI-Runtime nicht aktualisiert, vorhandene bleibt in Gebrauch: %s", describe_error(exc))
        return existing


def _install_runtime(
    asset: RuntimeAsset,
    pinned: Path,
    progress_callback: Callable[[int, int], None] | None,
    cancel_check: Callable[[], bool] | None,
) -> Path:
    rt_dir = get_runtime_dir()
    staging = Path(tempfile.mkdtemp(prefix=".neu-", dir=rt_dir))
    try:
        archive = staging / asset.filename
        _stream_download(
            asset.url,
            archive,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
            resume=False,
            expected_sha256=asset.sha256,
        )
        unpacked = staging / "inhalt"
        unpacked.mkdir()
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive, "r") as zf:
                _safe_extract_zip(zf, unpacked)
        else:
            with tarfile.open(archive, "r:gz") as tf:
                _safe_extract_tar(tf, unpacked)
        new_exe = next((p for p in unpacked.rglob(pinned.name) if p.is_file()), None)
        if new_exe is None:
            raise UserError(
                de="llama-server wurde im heruntergeladenen Archiv nicht gefunden.",
                en="llama-server was not found in the downloaded archive.",
            )
        _make_executable(new_exe)
        if not _is_runnable(new_exe):
            raise UserError(
                de="Die heruntergeladene KI-Runtime startet auf diesem System nicht (Details im Protokoll).",
                en="The downloaded AI engine does not start on this system (see the log for details).",
            )

        # Erst jetzt die alte Version anfassen; unter Windows darf sie dafür nicht laufen
        LocalTitleLLM.unload()
        if pinned.parent.exists():
            shutil.rmtree(pinned.parent)
        new_exe.parent.replace(pinned.parent)
        for old in rt_dir.iterdir():
            if old not in (staging, pinned.parent):
                if old.is_dir() and not old.is_symlink():
                    shutil.rmtree(old, ignore_errors=True)
                else:
                    old.unlink(missing_ok=True)
        return pinned
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _make_executable(server_exe: Path) -> None:
    """Setzt unter Linux/macOS Ausführungsrechte und entfernt unter macOS das Quarantäne-Attribut."""
    if sys.platform == "win32":
        return
    exec_bits = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    server_exe.chmod(server_exe.stat().st_mode | exec_bits)
    if sys.platform != "darwin":
        return
    try:
        for lib in server_exe.parent.glob("*.dylib"):
            if lib.is_file() and not lib.is_symlink():
                lib.chmod(lib.stat().st_mode | exec_bits)
        if shutil.which("xattr"):
            subprocess.run(
                ["xattr", "-dr", "com.apple.quarantine", str(server_exe.parent)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Quarantäne-Attribut nicht entfernt: %s", describe_error(exc))


def download_model(
    target_path: Path | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    url: str | None = None,
    model_key: str = DEFAULT_MODEL_KEY,
) -> Path:
    """Lädt das gewählte GGUF-Modell sicher (HTTPS + GGUF-Signaturprüfung + Resume) herunter."""
    spec = get_model_spec(model_key)
    dl_url = url if url is not None else spec.download_url
    min_bytes = CUSTOM_MODEL_MIN_VALID_BYTES if url is not None else spec.min_valid_bytes
    dest = Path(target_path) if target_path else get_default_model_path(spec.key)
    dest.parent.mkdir(parents=True, exist_ok=True)

    if dest.is_file() and dest.stat().st_size >= min_bytes and _has_gguf_magic(dest):
        size = dest.stat().st_size
        if progress_callback:
            progress_callback(size, size)
        dest.with_suffix(dest.suffix + ".part").unlink(missing_ok=True)  # Rest, falls Healthpy schneller war
        return dest

    _stream_download(
        dl_url,
        dest,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
        resume=True,
        expected_size=spec.download_size if url is None else 0,
        expected_sha256=spec.sha256 if url is None else "",
    )

    final_size = dest.stat().st_size
    if final_size < min_bytes or not _has_gguf_magic(dest):
        dest.unlink(missing_ok=True)
        size_mb = final_size / (1024 * 1024)
        raise UserError(
            de=f"Heruntergeladene Datei ist unvollständig oder keine gültige GGUF-Datei ({size_mb:.1f} MB).",
            en=f"The downloaded file is incomplete or not a valid GGUF file ({size_mb:.1f} MB).",
        )

    return dest


def _truncate_abstract(abstract: str, max_chars: int = 850) -> str:
    """Kürzt das Abstract sauber auf eine kompakte Länge für schnelle CPU-Inferenz."""
    text = re.sub(r"\s+", " ", (abstract or "").strip())
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    last_period = cut.rfind(". ")
    if last_period >= max_chars * 0.55:
        return cut[: last_period + 1]
    return cut.rsplit(" ", 1)[0]


def _clean_llm_output(raw_text: str) -> str:
    """Entfernt ggf. vorhandene <think>-Blöcke, Anführungszeichen, Labels und ungültige Zeichen."""
    if not raw_text:
        return ""
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw_text, flags=re.I)
    cleaned = re.sub(r"<think>[\s\S]*$", "", cleaned, flags=re.I)
    cleaned = cleaned.replace("<|im_end|>", "").strip()

    line = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
    line = re.sub(
        r"^(?:short\s+title|title|summary|filename|kurztitel|titel)\s*[:\-]\s*",
        "",
        line,
        flags=re.I,
    )
    line = line.strip('"\'`*•- ')
    line = line.replace(":", " ").replace("/", "-").replace("\\", "-")
    line = re.sub(r'[<>"|?*]', "", line)
    line = re.sub(r"\s+", " ", line).strip()
    if line.endswith(".") and not re.search(r"\b[A-Z]\.$", line):
        line = line[:-1].rstrip()
    return line


_GERMAN_LANG_WORDS: set[str] = {
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einer", "eines", "einem", "einen",
    "und", "oder", "für", "fuer", "über", "ueber", "von", "vom", "zur", "zum", "mit", "bei",
    "aus", "durch", "zwischen", "gegen", "auf", "ohne", "unter", "nach", "sowie", "mittels",
    "bewegung", "untersuchung", "bestimmung", "eigenschaften", "verfahren", "einfluss",
    "wirkung", "messung", "messungen", "teilchen", "flüssigkeit", "flüssigkeiten", "oberflächen",
    "magnetische", "magnetischen", "magnetischer", "starren", "zäher", "ebenen", "wänden",
    "widerstand", "theorie", "modellierung", "charakterisierung", "anwendung", "anwendungen",
}

_ENGLISH_LANG_WORDS: set[str] = {
    "the", "of", "and", "for", "on", "to", "with", "from", "by", "an", "into", "using", "via",
    "based", "between", "under", "through", "above", "below", "without", "within", "towards",
    "study", "analysis", "characterization", "characterisation", "measurement", "measurements",
    "spectroscopy", "magnetic", "superparamagnetic", "particles", "beads", "microspheres",
    "nanoparticles", "dynamics", "transport", "separation", "properties", "layers", "films",
    "surface", "surfaces", "fields", "field", "model", "modeling", "modelling", "effect",
    "effects", "method", "methods", "device", "devices", "controlled", "induced", "novel",
    "microfluidic", "exchange", "bias", "hysteresis", "susceptibility", "review", "detection",
}

_INCOMPLETE_END_WORDS: set[str] = {
    # Artikel, Präpositionen & Konjunktionen (EN + DE)
    "a", "an", "the", "of", "for", "in", "on", "by", "to", "with", "from", "at", "as",
    "and", "or", "but", "via", "using", "into", "over", "above", "under", "between",
    "through", "during", "within", "without", "towards", "toward", "based", "set",
    "und", "oder", "für", "von", "mit", "zu", "zum", "zur", "bei", "aus", "durch",
    "über", "unter", "zwischen", "gegen", "auf", "an", "ohne", "um",
    "der", "die", "das", "ein", "eine", "einer", "eines", "des", "dem", "den",
    # Typische hängende Adjektive/Modifizierer (dürfen keinen Titel beenden)
    "superparamagnetic", "polycrystalline", "magnetic", "hemispherical", "in-plane",
    "out-of-plane", "dynamic", "biological", "single", "static", "concentric", "elliptical",
    "microfluid", "microfluidic", "non-ionic", "primary", "immune", "double", "traveling",
    "travelling", "individual", "continuous", "artificial", "perpendicular", "exchange-bias",
    "controlled", "induced", "driven", "different", "various", "novel", "new", "high", "low",
    "large", "small", "rotating", "alternating", "uniform", "external", "local", "global",
    "thermal", "optical", "electrical", "chemical", "physical", "mechanical", "structural",
    "topographic", "patterned", "exchange", "magnetically",
    "two-dimensional", "three-dimensional", "close-to-substrate", "self-assembled",
    "magnetischen", "magnetischer", "magnetische", "starrer", "zäher", "parallelen", "ebenen",
}

_PREPOSITION_OR_CONJ: set[str] = {
    "in", "on", "of", "for", "by", "with", "via", "using", "from", "to", "at", "as",
    "and", "or", "under", "over", "above", "below", "between", "through", "during",
    "within", "without", "into", "towards", "toward", "versus", "vs",
    "und", "oder", "für", "von", "mit", "zu", "bei", "aus", "durch", "über", "unter",
    "zwischen", "gegen", "auf", "an", "ohne", "um", "im", "am", "vom", "zum", "zur",
}


def compute_soft_title_limit(max_length: int) -> int:
    """Weiche Obergrenze (+~22 %, mind. +14 Zeichen), damit vollständige, sinnvolle Titel nie am Ende abgehackt werden."""
    base = max(20, int(max_length))
    return base + max(14, int(round(base * 0.22)))


def _detect_incomplete_ending(candidate: str, original_title: str = "") -> str | None:
    """Prüft, ob ein gekürzter Titel mitten in einer Phrase abbricht oder das abschließende Substantiv verloren hat."""
    text = (candidate or "").strip()
    if not text:
        return "empty"
    # Abgebrochener Bindestrich-Stamm (z. B. "Magnetisierungs-")
    if text.endswith(("-", "–", "—", "/", ",")):
        return text.split()[-1]

    words = [w.strip(".,;:()[]{}\"'").lower() for w in text.split() if w.strip(".,;:()[]{}\"'")]
    if not words:
        return "empty"
    last = words[-1]
    if last in _INCOMPLETE_END_WORDS:
        return last

    # Dynamischer Präfix-Abgleich gegen den Originaltitel:
    # Wenn die letzten 2 Wörter im Original direkt vor einem Inhaltswort (Substantiv) stehen, wurde das Kopf-Nomen gekappt!
    if original_title and len(words) >= 2:
        orig_words = [
            w.strip(".,;:()[]{}\"'").lower()
            for w in original_title.split()
            if w.strip(".,;:()[]{}\"'")
        ]
        if len(orig_words) >= 3:
            tail2 = words[-2:]
            for idx in range(len(orig_words) - 2):
                if orig_words[idx : idx + 2] == tail2:
                    nxt = orig_words[idx + 2]
                    if nxt and nxt not in _PREPOSITION_OR_CONJ and len(nxt) >= 3:
                        return f"{last} (missing '{nxt}')"
    return None


def _looks_german(title: str, abstract: str = "") -> bool:
    """Erkennt deutschsprachige Texte über Wort-Scoring (Umlaute in Eigennamen wie 'Mössbauer' lösen kein Deutsch aus)."""
    sample = (title or "").strip()
    if not sample and abstract:
        sample = abstract[:800].strip()
    if not sample:
        return False

    def _score(txt: str) -> tuple[int, int]:
        low = txt.lower()
        de = 0
        en = 0
        if "ß" in low:
            de += 2
        if any(ch in low for ch in ("ä", "ö", "ü")):
            de += 1  # Nur schwaches Indiz (Mössbauer / Schrödinger / Häfeli in englischen Papern!)
        for w in re.findall(r"[a-zäöüß]+", low):
            if w in _GERMAN_LANG_WORDS:
                de += 2
            if w in _ENGLISH_LANG_WORDS:
                en += 2
        return de, en

    de_t, en_t = _score(sample)
    if de_t != en_t:
        return de_t > en_t and de_t >= 3

    if abstract and abstract.strip():
        de_a, en_a = _score(abstract[:1000])
        return de_a > en_a and de_a >= 4

    return False
def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _lower_posix_priority() -> None:
    """Senkt die Prozesspriorität des llama-server-Kindprozesses auf Linux/macOS (hält den Desktop flüssig)."""
    try:
        os.nice(10)
    except OSError:
        pass


class ContextLimitError(RuntimeError):
    """Anfrage und Antwort passen nicht in das Kontextfenster des lokalen Modells."""


def _raise_for_llm_status(resp: requests.Response) -> None:
    """Wie raise_for_status(), meldet ein überschrittenes Kontextfenster aber als ContextLimitError."""
    if resp.status_code == 400:
        try:
            error = resp.json().get("error")
        except (ValueError, AttributeError):
            error = None
        if isinstance(error, dict) and error.get("type") == "exceed_context_size_error":
            raise ContextLimitError(str(error.get("message") or "context size exceeded"))
    if resp.status_code >= 400:
        # Ohne den Meldungstext des Servers: der kann Teile der Anfrage und damit PDF-Text enthalten
        raise requests.HTTPError(f"HTTP {resp.status_code} {_llm_error_type(resp)}".strip())


def _llm_error_type(resp: requests.Response) -> str:
    try:
        error = resp.json().get("error")
        return str(error.get("type") or "")[:60] if isinstance(error, dict) else ""
    except (ValueError, AttributeError):
        return ""


# Pro Worker-Thread: ist die KI seit dem letzten Abholen ausgefallen?
_ai_failure_state = threading.local()


def take_ai_failure() -> bool:
    """True, wenn im aktuellen Thread eine KI-Anfrage gescheitert ist; setzt den Zustand zurück."""
    failed = getattr(_ai_failure_state, "value", False)
    _ai_failure_state.value = False
    return failed


class _ServerOutput:
    """Hält die letzten Ausgabezeilen des KI-Servers für das Protokoll bereit (nur im Speicher)."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._lines: deque[str] = deque(maxlen=40)
        self._thread: threading.Thread | None = None
        stream = getattr(proc, "stdout", None)
        if stream is not None:
            self._thread = threading.Thread(target=self._read, args=(stream,), daemon=True)
            self._thread.start()

    def _read(self, stream: Any) -> None:
        try:
            with stream:
                for line in stream:
                    text = line.decode("utf-8", errors="replace").strip()
                    if text and "api_key" not in text and "api-key" not in text:
                        self._lines.append(text[:300])
        except (OSError, ValueError):
            pass

    def tail(self) -> str:
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        return " | ".join(list(self._lines)[-12:]) or "keine Ausgabe"


# Pro Worker-Thread: wurde seit dem letzten Abholen ein Token-Limit erreicht?
_token_limit_state = threading.local()


def _note_token_limit(state: str) -> None:
    # "failed" ist die stärkere Aussage und wird nicht durch "shortened" ersetzt
    if getattr(_token_limit_state, "value", "") != TOKEN_LIMIT_FAILED:
        _token_limit_state.value = state


def take_token_limit_state() -> str:
    """Gibt den Token-Limit-Zustand des aktuellen Threads zurück und setzt ihn zurück."""
    state = getattr(_token_limit_state, "value", "")
    _token_limit_state.value = ""
    return state


class LocalTitleLLM:
    """Thread-sicherer Verwalter für den lokalen llama-server-Kindprozess (ein Auftrag nach dem anderen)."""

    # _lock schützt nur den Zustand und wird nie während eines Starts gehalten (die Oberfläche fragt ihn laufend ab).
    # _start_lock sorgt dafür, dass immer nur ein Thread einen Server startet.
    _lock = threading.Lock()
    _start_lock = threading.Lock()
    # Steigt mit jedem unload(): bricht laufende Starts ab und entwertet Aufträge, die davor begonnen haben
    _epoch: int = 0
    _job = threading.local()
    _proc: subprocess.Popen[bytes] | None = None
    _port: int = 0
    _loaded_path: str = ""
    _api_key: str = ""
    # Der Server bearbeitet immer nur eine Anfrage
    _request_lock = threading.Lock()
    _output: _ServerOutput | None = None
    _in_flight: int = 0
    _last_used_monotonic: float | None = None
    # Gesetzt, solange die App herunterfährt: laufende Worker dürfen keinen neuen Server mehr starten
    _closing: threading.Event = threading.Event()

    @classmethod
    def _detach_server_unlocked(cls) -> subprocess.Popen[bytes] | None:
        """Setzt den Zustand zurück und gibt den Prozess zum Beenden außerhalb des Locks zurück."""
        proc = cls._proc
        cls._proc = None
        cls._port = 0
        cls._loaded_path = ""
        cls._api_key = ""
        cls._last_used_monotonic = None
        return proc

    @staticmethod
    def _log_unexpected_exit(proc: subprocess.Popen[bytes] | None, output: _ServerOutput | None) -> None:
        if proc is not None and proc.poll() is not None:
            tail = output.tail() if output is not None else ""
            log.error("KI-Server unerwartet beendet (Exit %s): %s", proc.poll(), tail)

    @staticmethod
    def _terminate(proc: subprocess.Popen[bytes] | None) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
        except Exception:
            pass
        child_guard.release(proc)

    @classmethod
    def is_loaded(cls) -> bool:
        """Gibt True zurück, wenn llama-server aktuell im Hintergrund läuft."""
        with cls._lock:
            return cls._proc is not None and cls._proc.poll() is None

    @classmethod
    def unload(cls) -> None:
        """Beendet den Hintergrundprozess (auch einen gerade startenden) und gibt den Arbeitsspeicher frei.

        Aufträge, die vorher begonnen haben, starten ihn nicht erneut.
        """
        with cls._lock:
            cls._epoch += 1
            proc = cls._detach_server_unlocked()
        cls._terminate(proc)

    @classmethod
    @contextmanager
    def job(cls) -> Iterator[None]:
        """Klammert zusammengehörige KI-Aufrufe eines Threads: Nach einem unload() liefern weitere Aufrufe nichts."""
        cls._job.epoch = cls._epoch
        try:
            yield
        finally:
            cls._job.epoch = None

    @classmethod
    def _is_job_stale(cls) -> bool:
        epoch = getattr(cls._job, "epoch", None)
        return cls._closing.is_set() or (epoch is not None and epoch != cls._epoch)

    @classmethod
    def begin_shutdown(cls) -> None:
        """Beendet den Server und sperrt Neustarts bis `end_shutdown()`; laufende Anfragen brechen sofort ab."""
        cls._closing.set()
        cls.unload()

    @classmethod
    def end_shutdown(cls) -> None:
        """Hebt die Startsperre auf, sobald keine Worker mehr laufen."""
        cls._closing.clear()

    @classmethod
    def unload_if_idle(cls, idle_seconds: float = 60.0) -> bool:
        """Entlädt llama-server automatisch nach längerem Leerlauf, um seinen RAM freizugeben."""
        with cls._lock:
            if cls._proc is None:
                return False
            if cls._proc.poll() is not None:
                exited = cls._detach_server_unlocked()
                cls._log_unexpected_exit(exited, cls._output)
                cls._terminate(exited)
                return False
            if cls._in_flight > 0:
                return False
            if cls._last_used_monotonic is None or (time.monotonic() - cls._last_used_monotonic) < idle_seconds:
                return False
            proc = cls._detach_server_unlocked()
        cls._terminate(proc)
        return True

    @classmethod
    def _ensure_server_running(cls, model_path: Path) -> str | None:
        server_exe = get_llama_server_path()
        if server_exe is None:
            log.error("KI-Server nicht gestartet: llama-server fehlt")
            return None

        resolved = str(model_path.resolve())
        with cls._lock:
            if cls._proc is not None and cls._proc.poll() is None and cls._loaded_path == resolved:
                return f"http://127.0.0.1:{cls._port}"
            epoch = cls._epoch
            previous = cls._detach_server_unlocked()
            previous_output = cls._output
        cls._log_unexpected_exit(previous, previous_output)
        cls._terminate(previous)

        def _aborted() -> bool:
            return cls._closing.is_set() or cls._epoch != epoch

        api_key = secrets.token_hex(24)
        cpu_count = os.cpu_count() or 4
        # Nicht alle Kerne voll auslasten, damit das System beim Batch-Scannen flüssig bleibt
        n_threads = max(2, min(max(2, cpu_count - 2), 8))

        is_apple_silicon = sys.platform == "darwin" and platform.machine().lower() in ("arm64", "aarch64")
        # Auf Apple Silicon nutzt llama.cpp Metal GPU über Unified Memory (5-10x schneller);
        # falls Metal nicht verfügbar ist (z. B. headless VM), automatischer Fallback auf CPU (-ngl 0).
        ngl_attempts = ["99", "0"] if is_apple_silicon else ["0"]

        base_cmd = [
            str(server_exe),
            "-m", resolved,
            "--host", "127.0.0.1",
            "--parallel", "1",
            "-c", str(context_tokens_for_model(model_path)),
            "-b", "256",
            "-t", str(n_threads),
            "--reasoning-budget", "0",
            "--no-webui",
        ]

        popen_kwargs: dict[str, Any] = {
            "cwd": str(server_exe.parent),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
        }
        if sys.platform == "win32":
            create_no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            below_normal = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
            popen_kwargs["creationflags"] = create_no_win | below_normal
        else:
            popen_kwargs["preexec_fn"] = _lower_posix_priority

        env = _server_env(server_exe)
        # llama-server hebt sonst alte Prompts im RAM auf (bis 8 GB, bei Qwen ~310 MB je Dokument). Jede PDF ist
        # anders, der Cache nützt hier nichts. Als Umgebungsvariable, weil ältere Runtimes die Option nicht kennen.
        env["LLAMA_ARG_CACHE_RAM"] = "0"
        # Nicht als Argument: Die Kommandozeile können unter Linux alle Benutzer des Rechners lesen
        env["LLAMA_API_KEY"] = api_key
        popen_kwargs["env"] = env

        attempts = deque(ngl_attempts)
        port_retries = 2
        while attempts:
            if _aborted():
                return None
            port = _find_free_port()
            base_url = f"http://127.0.0.1:{port}"
            cmd = [*base_cmd, "--port", str(port), "-ngl", attempts[0]]
            try:
                proc = subprocess.Popen(cmd, **popen_kwargs)
            except OSError as exc:
                log.error("KI-Server nicht gestartet: %s", describe_error(exc))
                return None
            child_guard.tie_to_app(proc)
            output = _ServerOutput(proc)

            deadline = time.monotonic() + _SERVER_START_TIMEOUT_SEC
            while time.monotonic() < deadline:
                if proc.poll() is not None or _aborted():
                    break
                # Ohne Schlüssel: Antwortet hier ein fremdes Programm, soll es ihn nicht erfahren
                if cls._is_ready(base_url) and proc.poll() is None:
                    with cls._lock:
                        if _aborted():
                            break
                        cls._proc = proc
                        cls._output = output
                        cls._port = port
                        cls._loaded_path = resolved
                        cls._api_key = api_key
                        cls._last_used_monotonic = time.monotonic()
                    return base_url
                time.sleep(0.15)

            # Timeout oder Fehlstart -> Prozess sauber aufräumen, ggf. neuen Port oder CPU-Fallback probieren
            exit_code = proc.poll()
            cls._terminate(proc)
            if _aborted():
                return None
            reason = "Zeitüberschreitung" if exit_code is None else f"Exit {exit_code}"
            tail = output.tail()
            log.error("KI-Server nicht gestartet (%s, Modell %s): %s", reason, model_path.name, tail)
            if exit_code is not None and "bind" in tail and port_retries > 0:
                port_retries -= 1  # Ein anderes Programm hat den eben noch freien Port belegt
            else:
                attempts.popleft()
        return None

    @staticmethod
    def _is_ready(base_url: str) -> bool:
        """True, wenn dort ein bereiter llama-server antwortet, der einen Schlüssel verlangt.

        Belegt ein fremdes Programm den Port, fehlt die Ablehnung mit 401.
        """
        try:
            return (
                _LOCAL_SESSION.get(f"{base_url}/health", timeout=1.0).status_code == 200
                and _LOCAL_SESSION.get(f"{base_url}/props", timeout=1.0).status_code == 401
            )
        except Exception:
            return False

    @classmethod
    def _acquire_server(cls, model_path: Path) -> tuple[str, str] | None:
        with cls._start_lock:
            if cls._is_job_stale():
                return None
            base_url = cls._ensure_server_running(model_path)
            if not base_url:
                if not cls._is_job_stale():
                    _ai_failure_state.value = True
                return None
            with cls._lock:
                # Zwischen Start und hier kann unload() gelaufen sein
                if cls._is_job_stale():
                    return None
                cls._in_flight += 1
                cls._last_used_monotonic = time.monotonic()
                return base_url, cls._api_key

    @classmethod
    def _note_request_failure(cls, exc: Exception) -> None:
        """Protokolliert eine gescheiterte Anfrage, außer sie wurde durch Abbrechen oder Beenden beendet."""
        if cls._is_job_stale():
            return
        log.error("KI-Anfrage fehlgeschlagen: %s", describe_error(exc))
        _ai_failure_state.value = True

    @classmethod
    def _release_server(cls) -> None:
        with cls._lock:
            cls._in_flight = max(0, cls._in_flight - 1)
            cls._last_used_monotonic = time.monotonic()

    @classmethod
    def _chat_completion(
        cls,
        base_url: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        api_key: str = "",
    ) -> str:
        payload: dict[str, Any] = {
            "messages": messages,
            "temperature": 0.1,
            "top_p": 0.9,
            "repeat_penalty": 1.05,
            "max_tokens": max_tokens,
            "stop": ["\n", "<|im_end|>"],
            "chat_template_kwargs": {"enable_thinking": False},
        }
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        resp = _LOCAL_SESSION.post(
            f"{base_url}/v1/chat/completions",
            json=payload,
            headers=headers,
            timeout=30.0,
        )
        _raise_for_llm_status(resp)
        data = resp.json()
        return str(data["choices"][0]["message"].get("content") or "")

    @classmethod
    def summarize_title(
        cls,
        title: str,
        *,
        abstract: str = "",
        keywords: list[str] | None = None,
        max_length: int = 70,
        use_abstract: bool = True,
        from_abstract_only: bool = False,
        custom_model_path: str = "",
        model_key: str = DEFAULT_MODEL_KEY,
    ) -> str | None:
        """Fasst einen Titel oder (bei from_abstract_only=True) direkt das Abstract zusammen."""
        model_path = resolve_model_path(custom_model_path, model_key)
        if not is_runtime_ready() or not is_model_ready(custom_model_path, model_key):
            return None

        target_budget = max(24, int(max_length))
        # Physik-/Fachwörter sind im Schnitt 9-11 Zeichen lang -> lieber ~15 % Puffer + Wortziel angeben!
        aim_chars = max(24, int(round(target_budget * 0.85)))
        max_words = max(4, min(8, target_budget // 10))
        min_words = max(3, max_words - 2)
        abstract_mode = bool(from_abstract_only and abstract.strip())
        is_german = _looks_german(abstract if abstract_mode else title, "" if abstract_mode else abstract)
        lang_rule = (
            "- LANGUAGE: The source text is GERMAN. Write the output STRICTLY in GERMAN. NEVER translate to English!"
            if is_german
            else "- LANGUAGE: Keep the EXACT original language of the paper (NEVER translate, even if German names like Mössbauer or Schrödinger appear)."
        )

        if abstract_mode:
            system_prompt = (
                "You write a concise, complete, descriptive filename title summarizing the core scientific content of a paper's abstract.\n"
                "Rules:\n"
                f"- Aim for {min_words} to {max_words} words (around {aim_chars} chars, soft limit {target_budget} chars).\n"
                "- Output ONLY the filename title on ONE line. No quotes, no labels, no trailing period.\n"
                "- GRAMMAR: Always write a COMPLETE, meaningful noun phrase. NEVER cut off the end or end on an adjective, modifier, or preposition.\n"
                "- Base the title primarily on the ABSTRACT (capture the concrete topic, method, or main finding, even if the original title is vague or short).\n"
                "- Stay STRICTLY faithful to the abstract. NEVER invent details.\n"
                "- Use standard scientific abbreviations (e.g. CO2, VOCs, MRI, DLVO, AFM) when natural.\n"
                f"{lang_rule}\n"
                "- Never use characters invalid in filenames (: / \\ * ? \" < > |).\n"
                "Example EN: Abstract describes how superparamagnetic beads arranged in rows move under rotating fields to mix microchannels -> Superparamagnetic bead rows for microfluidic mixing\n"
                "Example DE: Abstract beschreibt Messung magnetischer Streufelder über künstlichen Domänen mittels MFM -> MFM-Messung magnetischer Streufelder über Domänen"
            )
            user_parts: list[str] = []
            if title.strip():
                user_parts.append(f"Original title (context only): {title}")
            if keywords:
                kw_str = ", ".join(k.strip() for k in keywords[:6] if k.strip())
                if kw_str:
                    user_parts.append(f"Keywords: {kw_str}")
            user_parts.append(f"Abstract: {_truncate_abstract(abstract, 1100)}")
            lang_reminder = "in GERMAN, " if is_german else ""
            user_parts.append(
                f"Complete filename title from abstract ({lang_reminder}{min_words}-{max_words} words, ~{aim_chars} chars):"
            )
        else:
            system_prompt = (
                "You compress long scientific paper titles into concise, complete, meaningful filename titles.\n"
                "Rules:\n"
                f"- Aim for {min_words} to {max_words} words (around {aim_chars} chars, target <= {target_budget} chars).\n"
                "- Output ONLY the shortened title on ONE line. No quotes, no labels, no trailing period.\n"
                "- GRAMMAR: Output MUST be a COMPLETE, self-contained noun phrase. NEVER truncate mid-phrase and NEVER drop the final noun or end on an adjective/preposition.\n"
                "- HOW TO SHORTEN: Compress the MIDDLE by dropping filler words (e.g. 'On the origin of', 'Characterization of', 'A novel', 'Controlled', 'Study of', 'Modifications in') while KEEPING the core subject AND the final head noun.\n"
                "- Stay STRICTLY faithful to the ORIGINAL TITLE. Never replace the title's subject with unrelated details from the abstract.\n"
                "- Use standard scientific abbreviations (e.g. CO2, VOCs, MRI, AFM) when natural.\n"
                f"{lang_rule}\n"
                "- Never use characters invalid in filenames (: / \\ * ? \" < > |).\n"
                "Examples:\n"
                "- 'Experimental characterization of thermal conductivity in nanoporous silicon membranes' -> Thermal conductivity of nanoporous silicon membranes\n"
                "- 'On the origin of strain-induced bandgap modifications in epitaxial semiconductor heterostructures' -> Strain-induced bandgap shifts in epitaxial heterostructures\n"
                "- 'A novel microfluidic platform for optical trapping and sorting of individual fluorescent polymer droplets' -> Microfluidic optical trapping and sorting of polymer droplets\n"
                "- 'Do carbon dioxide, volatile organic compounds and atmospheric pressure affect cognitive performance in indoor environments? Results of a large-scale experiment with simulated flights' -> CO2, VOCs and pressure effects on cognition in flights\n"
                "- 'Über die von der molekularkinetischen Theorie der Wärme geforderte Bewegung von in ruhenden Flüssigkeiten suspendierten Teilchen' -> Molekularkinetische Theorie suspendierter Teilchen in Flüssigkeiten"
            )
            user_parts = [f"Full title ({len(title)} chars): {title}"]
            if keywords:
                kw_str = ", ".join(k.strip() for k in keywords[:5] if k.strip())
                if kw_str:
                    user_parts.append(f"Keywords: {kw_str}")
            if use_abstract and abstract.strip():
                user_parts.append(
                    f"Abstract (for clarifying terms and context — keep the title's core topic): {_truncate_abstract(abstract, 500)}"
                )
            lang_reminder = "in GERMAN, " if is_german else ""
            user_parts.append(
                f"Complete shortened title ({lang_reminder}{min_words}-{max_words} words, ~{aim_chars} chars, keep the final noun):"
            )
        user_prompt = "\n".join(user_parts)

        acquired = cls._acquire_server(model_path)
        if not acquired:
            return None
        base_url, api_key = acquired
        best_complete: str = ""
        best_any: str = ""
        try:
            with cls._request_lock:
                messages = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ]
                orig_ref = "" if abstract_mode else title

                for attempt in range(3):
                    raw = cls._chat_completion(
                        base_url,
                        messages,
                        max_tokens=48 if attempt == 0 else 40,
                        api_key=api_key,
                    )
                    cand = _clean_llm_output(raw)
                    if not cand or len(cand) < 8:
                        break

                    trunc_issue = _detect_incomplete_ending(cand, orig_ref)
                    too_long = len(cand) > target_budget
                    verbatim_over = (not abstract_mode) and cand.lower() == title.strip().lower() and too_long

                    if not trunc_issue:
                        if not best_complete:
                            best_complete = cand
                        else:
                            # Bevorzuge vollständigen Titel <= target_budget; sonst den kürzesten vollständigen
                            cur_in = len(cand) <= target_budget
                            best_in = len(best_complete) <= target_budget
                            if (cur_in and not best_in) or (cur_in == best_in and len(cand) < len(best_complete)):
                                best_complete = cand
                    elif not best_any or len(cand) < len(best_any):
                        best_any = cand

                    # Perfekter Treffer: vollständig, grammatisch sauber und im Zielbudget!
                    if not trunc_issue and not too_long:
                        return cand

                    if attempt == 2:
                        break

                    # Gezieltes Feedback für den nächsten Versuch (Wortzahl statt nur Zeichen!)
                    messages.append({"role": "assistant", "content": cand})
                    cur_words = len(cand.split())
                    if trunc_issue:
                        feedback = (
                            f"That ended mid-phrase on '{trunc_issue}'. "
                            f"Rewrite as a COMPLETE, self-contained noun phrase in {min_words}-{max_words} words "
                            f"(around {aim_chars} chars) that keeps the final noun. Output ONLY the title."
                        )
                    elif verbatim_over or too_long:
                        over_by = len(cand) - target_budget
                        drop_words = max(1, (over_by // 9) + 1)
                        target_w = max(3, min(max_words, cur_words - drop_words))
                        feedback = (
                            f"That was {len(cand)} characters ({cur_words} words), slightly over the {target_budget}-char goal. "
                            f"Compress the MIDDLE by dropping filler words (e.g. characterization, study, novel, controlled, modifications, measurements) "
                            f"and rewrite as a COMPLETE noun phrase in at most {target_w} words while KEEPING the final noun. "
                            "Output ONLY the title."
                        )
                    else:
                        break
                    messages.append({"role": "user", "content": feedback})

                # Auswahl: lieber vollständiger, sinnvoller Titel (auch etwas über dem Ziel) als ein abgehackter!
                if best_complete:
                    return best_complete
                if best_any:
                    return best_any
        except ContextLimitError:
            # Bereits gefundene Titel bleiben nutzbar (nur die Nachbesserung passte nicht mehr)
            if best_complete or best_any:
                return best_complete or best_any
            # Passt nur der Abstract nicht, versucht der Aufrufer es danach noch mit dem Titel allein
            has_title_fallback = from_abstract_only and bool(title.strip())
            _note_token_limit(TOKEN_LIMIT_SHORTENED if has_title_fallback else TOKEN_LIMIT_FAILED)
            return None
        except Exception as exc:
            cls._note_request_failure(exc)
            return None
        finally:
            cls._release_server()

        return None

    @staticmethod
    def _request_metadata(
        base_url: str,
        api_key: str,
        system_prompt: str,
        hint_line: str,
        excerpt: str,
    ) -> tuple[str, bool]:
        """Stellt eine Metadaten-Anfrage. Rückgabe: (Antworttext, Antwort am Ausgabelimit abgeschnitten)."""
        payload: dict[str, Any] = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": f"{hint_line}\n\nExtracted PDF front-matter text:\n{excerpt}\n\nJSON:",
                },
            ],
            "temperature": 0.0,
            "max_tokens": METADATA_MAX_TOKENS,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        resp = _LOCAL_SESSION.post(
            f"{base_url}/v1/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
            timeout=METADATA_TIMEOUT_SEC,
        )
        _raise_for_llm_status(resp)
        data = resp.json()
        choice = data["choices"][0]
        cut_off = choice.get("finish_reason") == "length"
        used = (data.get("usage") or {}).get("completion_tokens")
        if cut_off and isinstance(used, int) and used < METADATA_MAX_TOKENS:
            # Nicht max_tokens, sondern das Kontextfenster hat die Antwort beendet
            raise ContextLimitError("context window exhausted during generation")
        return str(choice["message"].get("content") or ""), cut_off

    @classmethod
    def extract_metadata_from_text(
        cls,
        front_text: str,
        *,
        page_count: int = 0,
        hint_doc_type: str = "",
        allow_general_document: bool = False,
        custom_model_path: str = "",
        model_key: str = DEFAULT_MODEL_KEY,
    ) -> dict[str, str] | None:
        """Extrahiert fehlende Metadaten (Paper, Buch oder sonstiges Dokument) lokal per KI als JSON."""
        model_path = resolve_model_path(custom_model_path, model_key)
        if not front_text or not front_text.strip():
            return None
        if not is_runtime_ready() or not is_model_ready(custom_model_path, model_key):
            return None

        excerpt = front_text.strip()[:2800]
        if allow_general_document:
            system_prompt = (
                "You analyze OCR/text from the first pages of a PDF and return structured naming metadata.\n"
                "Return ONLY a single valid JSON object with these exact string keys:\n"
                '{"doc_type": "paper" or "book" or "document", "year": "", "date": "", "author": "", '
                '"journal": "", "volume": "", "pages": "", "edition": "", "title": ""}\n'
                "Rules for doc_type:\n"
                '- "paper": scientific journal article, conference paper, preprint, or academic thesis '
                "(Bachelor/Master/PhD thesis, Dissertation, Diplomarbeit).\n"
                '- "book": textbook, monograph, scientific handbook, or university lecture notes.\n'
                '- "document": ONLY when the PDF is clearly NONE of paper, thesis, or textbook/book '
                "(e.g. invoice/Rechnung, receipt/Quittung, tax return/Steuererklärung, user manual/Anleitung, "
                "contract/Vertrag, official letter/Bescheid, bank statement, ticket, travel reimbursement, email, certificate).\n"
                "Rules for paper/book:\n"
                '- Use empty string "" for any field not clearly present. NEVER invent values. Leave "date" empty.\n'
                "- year: 4-digit PUBLICATION or COPYRIGHT year (NOT Received date, NOT scan date).\n"
                '- author: For papers, ONLY first author surname (e.g. "Gregory", "de Gennes"). '
                'For 2-author books, "Author1-Author2" (e.g. "Bergmann-Schaefer"). '
                "NEVER put publishers, universities, or corrupted text as author.\n"
                '- journal, volume, pages: for papers only (empty for books). edition: book edition >= 2 as number only ("2").\n'
                "- title: Clean full MAIN title of the paper or book.\n"
                'Rules for doc_type "document":\n'
                '- Leave "year", "author", "journal", "volume", "pages", "edition" empty ("").\n'
                '- date: Include ONLY when a date is genuinely helpful for filing this document:\n'
                '  * "YYYY_MM" (e.g. "2026_12") for invoices, bills, receipts, bank statements, letters, tickets, claims.\n'
                '  * "YYYY" (e.g. "2024") for annual documents like tax returns or yearly certificates.\n'
                '  * "" (empty) when a date is NOT helpful (e.g. user manuals, product guides, brochures, recipes).\n'
                "- title: Short, clear hyphen-separated summary in the document's OWN language (2-5 words, max 50 chars, "
                "NO date inside title), e.g.:\n"
                '  * German invoice from Röstmarket (Dec 2026) -> "date": "2026_12", "title": "Rechnung-Röstmarket"\n'
                '  * German 2024 tax return -> "date": "2024", "title": "Steuererklärung"\n'
                '  * German coffee machine manual -> "date": "", "title": "Anleitung-Kaffeemaschine"\n'
                '  * English electricity bill (Oct 2025) -> "date": "2025_10", "title": "Invoice-Electricity"\n'
                '  * English camera user manual -> "date": "", "title": "Manual-Sony-A7IV"\n'
                "- Output ONLY raw JSON, no markdown code fences, no explanation."
            )
        else:
            system_prompt = (
                "You extract bibliographic metadata from OCR/text of the first pages of a scientific PDF "
                "(either a journal paper or a textbook/book).\n"
                "Return ONLY a single valid JSON object with these exact string keys:\n"
                '{"doc_type": "paper" or "book", "year": "", "author": "", "journal": "", '
                '"volume": "", "pages": "", "edition": "", "title": ""}\n'
                "Rules:\n"
                '- Use empty string "" for any field not clearly present in the text. NEVER invent values.\n'
                "- year: 4-digit PUBLICATION or COPYRIGHT year (NOT the Received date and NOT a scan date).\n"
                '- author: For papers, ONLY the first author\'s surname (e.g. "Gregory", "de Gennes"). '
                "For books with 1 or 3+ authors (or 'Edited by ...' editors), first author's/editor's surname; "
                'for 2-author books, "Author1-Author2" (e.g. "Bergmann-Schaefer", "Butt-Kappl", "Happel-Brenner"). '
                "NEVER put publishers, universities, research schools, subtitles, or corrupted text as author.\n"
                "- journal: Full or abbreviated journal name (empty for books).\n"
                '- volume: Volume number only, e.g. "83" (empty for books).\n'
                '- pages: Page range or article ID, e.g. "138-145" or "114809" (empty for books).\n'
                '- edition: Only for books with edition >= 2, as number only e.g. "2" or "3" (empty for 1st edition or papers).\n'
                "- title: Clean full MAIN title of the paper or book (NEVER a publisher name like Wiley-VCH, Springer, or Elsevier; fix obvious OCR spacing if needed).\n"
                "- Output ONLY raw JSON, no markdown code fences, no explanation."
            )

        hint_line = f"PDF page count: {page_count}."
        if hint_doc_type:
            hint_line += f" Suspected type: {hint_doc_type}."

        acquired = cls._acquire_server(model_path)
        if not acquired:
            return None
        base_url, api_key = acquired
        try:
            with cls._request_lock:
                for attempt in range(_MAX_EXCERPT_ATTEMPTS):
                    try:
                        raw, cut_off = cls._request_metadata(base_url, api_key, system_prompt, hint_line, excerpt)
                    except ContextLimitError:
                        excerpt = excerpt[: int(len(excerpt) * _EXCERPT_SHRINK_FACTOR)]
                        continue
                    result = _parse_llm_metadata_json(raw)
                    if result is None and cut_off:
                        _note_token_limit(TOKEN_LIMIT_FAILED)
                    elif result is not None and attempt > 0:
                        _note_token_limit(TOKEN_LIMIT_SHORTENED)
                    return result
                _note_token_limit(TOKEN_LIMIT_FAILED)
                return None
        except Exception as exc:
            cls._note_request_failure(exc)
            return None
        finally:
            cls._release_server()


def _parse_llm_metadata_json(raw: str) -> dict[str, str] | None:
    """Parst robust ein JSON-Objekt aus der LLM-Antwort."""
    if not raw:
        return None
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.I)
    cleaned = re.sub(r"```(?:json)?", "", cleaned, flags=re.I).replace("```", "").strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    result: dict[str, str] = {}
    for key in ("doc_type", "year", "date", "author", "journal", "volume", "pages", "edition", "title"):
        val = data.get(key)
        if val is None:
            result[key] = ""
        else:
            s = str(val).strip()
            if s.lower() in ("null", "none", "n/a", "unknown", "unbekannt"):
                s = ""
            result[key] = s

    # Jahr validieren (4-stellig 1800-2099)
    if result["year"] and not re.fullmatch(r"(?:18|19|20)\d{2}", result["year"]):
        ym = re.search(r"\b((?:18|19|20)\d{2})\b", result["year"])
        result["year"] = ym.group(1) if ym else ""

    # Optionales Dokument-Datum normalisieren ('YYYY_MM' oder 'YYYY')
    if result["date"]:
        result["date"] = normalize_document_date(result["date"])

    dt_low = result["doc_type"].lower()
    if dt_low in ("paper", "article", "preprint", "thesis", "dissertation"):
        result["doc_type"] = "paper"
    elif dt_low in ("book", "textbook", "monograph", "handbook"):
        result["doc_type"] = "book"
    elif dt_low in ("document", "other", "general", "invoice", "manual", "letter", "receipt", "contract", "bill", "form"):
        result["doc_type"] = "document"
    else:
        result["doc_type"] = ""

    return result


atexit.register(LocalTitleLLM.unload)
