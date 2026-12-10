"""Integriertes lokales Sprachmodell (Qwen3.5-2B GGUF) über offizielle llama.cpp Runtime (Windows & Linux).

Nutzt die offiziellen vorgebauten llama.cpp-Binaries mit automatischer CPU-Feature-Erkennung
(SSE4.2 / AVX2 / Alder Lake / AVX-512 / ARM64) als gekapselten Hintergrundprozess auf 127.0.0.1 –
ohne Ollama, ohne C++-Compiler und ohne AVX-512-Abstürze auf Intel 12./13./14. Gen oder Ryzen CPUs.
"""

from __future__ import annotations

import atexit
from collections.abc import Callable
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
import threading
import time
from typing import Any
from urllib.parse import urlparse
import zipfile

import requests

from . import __version__
from .config import get_config_dir
from .resources import recommended_llama_parallel_slots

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

MODEL_SHORT_NAME = "Qwen3.5-2B"
MODEL_DISPLAY_NAME = "Qwen3.5-2B (Q4_K_M)"
MODEL_SIZE_HINT = "~1,3 GB"
MODEL_FILENAME = "Qwen3.5-2B-Q4_K_M.gguf"
MODEL_DOWNLOAD_URL = (
    "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/main/"
    "Qwen3.5-2B-Q4_K_M.gguf"
)
# Plausibilitätsgrenze (Qwen3.5-2B-Q4_K_M.gguf ist 1.280.835.840 Bytes ≈ 1,28 GB groß)
MODEL_MIN_VALID_BYTES = 900_000_000

# Gepinnter Fallback-Release von ggml-org/llama.cpp (falls GitHub-API-Rate-Limit greift)
_FALLBACK_LLAMA_TAG = "b13099"
_LLAMA_RELEASES_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=10"


def get_default_model_path() -> Path:
    """Standard-Speicherpfad für das lokale GGUF-Modell."""
    models_dir = get_config_dir() / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    return models_dir / MODEL_FILENAME


def get_runtime_dir() -> Path:
    """Speicherordner für die offizielle lokale llama.cpp-Engine."""
    rt_dir = get_config_dir() / "runtime"
    rt_dir.mkdir(parents=True, exist_ok=True)
    return rt_dir


def resolve_model_path(custom_path: str = "") -> Path:
    """Gibt den aktiven Modellpfad zurück (nutzerdefiniert oder Standardpfad)."""
    if custom_path and custom_path.strip():
        return Path(custom_path.strip())
    return get_default_model_path()


def get_llama_server_path() -> Path | None:
    """Sucht die lokale llama-server-Binary (im App-Runtime-Ordner oder im PATH)."""
    exe_name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    rt_dir = get_runtime_dir()

    direct = rt_dir / exe_name
    if direct.is_file():
        return direct

    # Auch Unterordner prüfen (falls tar.gz/zip einen Top-Level-Ordner mitbringt)
    try:
        for found in rt_dir.rglob(exe_name):
            if found.is_file():
                return found
    except OSError:
        pass

    in_path = shutil.which(exe_name)
    if in_path:
        return Path(in_path)
    return None


def is_runtime_ready() -> bool:
    """Prüft, ob die offizielle llama-server-Binary einsatzbereit ist."""
    return get_llama_server_path() is not None


# Abwärtskompatibler Alias für bestehende Aufrufer
is_llama_cpp_available = is_runtime_ready


def _has_gguf_magic(path: Path) -> bool:
    """Prüft die GGUF-Dateisignatur (ersten 4 Bytes == b'GGUF')."""
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == _GGUF_MAGIC
    except OSError:
        return False


def is_model_ready(custom_path: str = "") -> bool:
    """Prüft, ob die GGUF-Modelldatei vorhanden, groß genug und eine gültige GGUF-Datei ist."""
    path = resolve_model_path(custom_path)
    try:
        return path.is_file() and path.stat().st_size >= MODEL_MIN_VALID_BYTES and _has_gguf_magic(path)
    except OSError:
        return False


def get_model_size_mb(custom_path: str = "") -> float:
    path = resolve_model_path(custom_path)
    try:
        if path.is_file():
            return path.stat().st_size / (1024 * 1024)
    except OSError:
        pass
    return 0.0


def _platform_runtime_asset_patterns() -> tuple[list[str], str]:
    """Gibt passende Asset-Namensmuster und Fallback-Dateinamen für das aktuelle System zurück."""
    machine = platform.machine().lower()
    is_arm = machine in ("arm64", "aarch64")

    if sys.platform == "win32":
        if is_arm:
            return ["bin-win-cpu-arm64.zip"], f"llama-{_FALLBACK_LLAMA_TAG}-bin-win-cpu-arm64.zip"
        return ["bin-win-cpu-x64.zip"], f"llama-{_FALLBACK_LLAMA_TAG}-bin-win-cpu-x64.zip"

    if sys.platform == "darwin":
        if is_arm:
            return ["bin-macos-arm64.tar.gz", "bin-macos-arm64.zip"], f"llama-{_FALLBACK_LLAMA_TAG}-bin-macos-arm64.tar.gz"
        return ["bin-macos-x64.tar.gz", "bin-macos-x64.zip"], f"llama-{_FALLBACK_LLAMA_TAG}-bin-macos-x64.tar.gz"

    # Linux
    if is_arm:
        return (
            ["bin-ubuntu-arm64.tar.gz", "bin-ubuntu-vulkan-arm64.tar.gz"],
            f"llama-{_FALLBACK_LLAMA_TAG}-bin-ubuntu-vulkan-arm64.tar.gz",
        )
    return (
        ["bin-ubuntu-x64.tar.gz", "bin-ubuntu-x64.zip"],
        f"llama-{_FALLBACK_LLAMA_TAG}-bin-ubuntu-x64.tar.gz",
    )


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
        raise RuntimeError(
            f"SHA-256-Prüfsumme stimmt nicht überein (erwartet {expected_hex[:12]}…, erhalten {actual[:12]}…)."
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


def _resolve_runtime_download_url() -> tuple[str, str, str]:
    """Ermittelt Download-URL, Dateiname und ggf. SHA-256-Digest für das offizielle llama.cpp-Release."""
    patterns, fallback_name = _platform_runtime_asset_patterns()
    try:
        resp = requests.get(
            _LLAMA_RELEASES_API,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/vnd.github+json"},
            timeout=10,
        )
        if resp.status_code == 200:
            for release in resp.json():
                tag = str(release.get("tag_name") or "")
                if not tag.startswith("b"):
                    continue
                assets = release.get("assets") or []
                for pat in patterns:
                    for asset in assets:
                        name = str(asset.get("name") or "")
                        if name.lower().endswith(pat):
                            url = str(asset.get("browser_download_url") or "")
                            digest = str(asset.get("digest") or "")
                            sha256 = ""
                            if digest.lower().startswith("sha256:"):
                                cand = digest.split(":", 1)[1].strip()
                                if re.fullmatch(r"[0-9a-fA-F]{64}", cand):
                                    sha256 = cand.lower()
                            if url:
                                _validate_download_url(url)
                                return url, name, sha256
    except Exception:
        pass

    fallback_url = f"https://github.com/ggml-org/llama.cpp/releases/download/{_FALLBACK_LLAMA_TAG}/{fallback_name}"
    return fallback_url, fallback_name, ""


def _stream_download(
    url: str,
    dest: Path,
    *,
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    resume: bool = True,
) -> Path:
    """Lädt eine Datei per HTTPS-Streaming (optional mit Resume) sicher über eine .part-Datei."""
    _validate_download_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest.with_suffix(dest.suffix + ".part")
    existing_bytes = part_path.stat().st_size if (resume and part_path.is_file()) else 0

    headers = {"User-Agent": _USER_AGENT}
    if existing_bytes > 0:
        headers["Range"] = f"bytes={existing_bytes}-"

    with requests.get(url, headers=headers, stream=True, allow_redirects=True, timeout=30) as resp:
        if urlparse(resp.url).scheme != "https":
            raise ValueError(f"Unsichere Weiterleitung auf Nicht-HTTPS abgelehnt: {resp.url}")
        if resp.status_code == 416 and existing_bytes > 0:
            part_path.replace(dest)
            if progress_callback:
                progress_callback(existing_bytes, existing_bytes)
            return dest

        resp.raise_for_status()
        resuming = resp.status_code == 206 and existing_bytes > 0
        if not resuming:
            existing_bytes = 0

        content_len = int(resp.headers.get("Content-Length") or 0)
        total_bytes = (existing_bytes + content_len) if content_len > 0 else 0
        downloaded = existing_bytes

        mode = "ab" if resuming else "wb"
        with open(part_path, mode) as fh:
            if progress_callback and total_bytes > 0:
                progress_callback(downloaded, total_bytes)
            for chunk in resp.iter_content(chunk_size=1024 * 512):
                if cancel_check and cancel_check():
                    raise InterruptedError("Download wurde abgebrochen.")
                if not chunk:
                    continue
                fh.write(chunk)
                downloaded += len(chunk)
                if progress_callback:
                    progress_callback(downloaded, total_bytes)

    part_path.replace(dest)
    return dest


def download_llama_runtime(
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> Path:
    """Lädt die offizielle llama.cpp-Runtime (~25 MB) herunter, prüft Integrität und entpackt sie sicher."""
    existing = get_llama_server_path()
    if existing is not None:
        return existing

    rt_dir = get_runtime_dir()
    url, archive_name, expected_sha256 = _resolve_runtime_download_url()
    archive_path = rt_dir / Path(archive_name).name

    _stream_download(
        url,
        archive_path,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
        resume=False,
    )

    try:
        if expected_sha256:
            _verify_file_sha256(archive_path, expected_sha256)
        if archive_name.endswith(".zip"):
            with zipfile.ZipFile(archive_path, "r") as zf:
                _safe_extract_zip(zf, rt_dir)
        elif archive_name.endswith(".tar.gz") or archive_name.endswith(".tgz"):
            with tarfile.open(archive_path, "r:gz") as tf:
                _safe_extract_tar(tf, rt_dir)
        else:
            raise RuntimeError(f"Unbekanntes Archivformat: {archive_name}")
    finally:
        archive_path.unlink(missing_ok=True)

    server_exe = get_llama_server_path()
    if server_exe is None:
        raise RuntimeError("llama-server wurde im heruntergeladenen Archiv nicht gefunden.")

    # Auf Linux/macOS Ausführungsrechte sicherstellen
    if sys.platform != "win32":
        mode = server_exe.stat().st_mode
        server_exe.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    return server_exe


def download_model(
    target_path: Path | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    url: str = MODEL_DOWNLOAD_URL,
) -> Path:
    """Lädt das Qwen3.5-2B GGUF-Modell sicher (HTTPS + GGUF-Signaturprüfung + Resume) herunter."""
    dest = Path(target_path) if target_path else get_default_model_path()
    dest.parent.mkdir(parents=True, exist_ok=True)

    if dest.is_file() and dest.stat().st_size >= MODEL_MIN_VALID_BYTES and _has_gguf_magic(dest):
        size = dest.stat().st_size
        if progress_callback:
            progress_callback(size, size)
        return dest

    _stream_download(
        url,
        dest,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
        resume=True,
    )

    final_size = dest.stat().st_size
    if final_size < MODEL_MIN_VALID_BYTES or not _has_gguf_magic(dest):
        dest.unlink(missing_ok=True)
        raise RuntimeError(
            f"Heruntergeladene Datei ist unvollständig oder keine gültige GGUF-Datei "
            f"({final_size / (1024 * 1024):.1f} MB)."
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


def _build_qwen3_non_thinking_prompt(messages: list[dict[str, str]]) -> str:
    """Erzeugt das offizielle Qwen3 / Qwen3.5 ChatML-Prompt mit deaktiviertem Thinking-Modus."""
    parts: list[str] = []
    for msg in messages:
        role = msg["role"]
        content = msg["content"]
        if role == "assistant":
            parts.append(f"<|im_start|>assistant\n<think>\n\n</think>\n\n{content}<|im_end|>\n")
        else:
            parts.append(f"<|im_start|>{role}\n{content}<|im_end|>\n")
    parts.append("<|im_start|>assistant\n<think>\n\n</think>\n\n")
    return "".join(parts)


def _looks_german(text: str) -> bool:
    """Einfache Heuristik zur Erkennung deutschsprachiger Titel (verhindert Übersetzung ins Englische)."""
    if not text:
        return False
    low = text.lower()
    if any(ch in low for ch in ("ä", "ö", "ü", "ß")):
        return True
    german_hits = len(
        re.findall(r"\b(?:der|die|das|den|dem|des|ein|eine|einer|eines|und|für|über|von|zur|zum|mit|bei|im|am)\b", low)
    )
    return german_hits >= 2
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


class LocalTitleLLM:
    """Thread-sicherer Verwalter für den lokalen llama-server-Kindprozess (Qwen3.5-2B) mit Continuous-Batching-Slots."""

    _lock = threading.Lock()
    _proc: subprocess.Popen[bytes] | None = None
    _port: int = 0
    _loaded_path: str = ""
    _api_key: str = ""
    _parallel_slots: int = 1
    _slot_sem: threading.Semaphore = threading.Semaphore(1)
    _in_flight: int = 0
    _last_used_monotonic: float = 0.0

    @classmethod
    def _stop_server_unlocked(cls) -> None:
        proc = cls._proc
        cls._proc = None
        cls._port = 0
        cls._loaded_path = ""
        cls._api_key = ""
        cls._parallel_slots = 1
        cls._last_used_monotonic = 0.0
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

    @classmethod
    def is_loaded(cls) -> bool:
        """Gibt True zurück, wenn llama-server aktuell im Hintergrund läuft."""
        with cls._lock:
            return cls._proc is not None and cls._proc.poll() is None

    @classmethod
    def get_parallel_slots(cls) -> int:
        """Aktive (oder empfohlene) Parallel-Slots des lokalen llama-server."""
        with cls._lock:
            if cls._proc is not None and cls._proc.poll() is None:
                return cls._parallel_slots
        return recommended_llama_parallel_slots()

    @classmethod
    def unload(cls) -> None:
        """Beendet den Hintergrundprozess sauber und gibt den Arbeitsspeicher frei."""
        with cls._lock:
            cls._stop_server_unlocked()

    @classmethod
    def unload_if_idle(cls, idle_seconds: float = 60.0) -> bool:
        """Entlädt llama-server automatisch nach längerem Leerlauf, um ~1,6 GB RAM freizugeben."""
        with cls._lock:
            if cls._proc is None:
                return False
            if cls._proc.poll() is not None:
                cls._stop_server_unlocked()
                return False
            if cls._in_flight > 0:
                return False
            if cls._last_used_monotonic > 0.0 and (time.monotonic() - cls._last_used_monotonic) >= idle_seconds:
                cls._stop_server_unlocked()
                return True
            return False

    @classmethod
    def _ensure_server_running(cls, model_path: Path) -> str | None:
        server_exe = get_llama_server_path()
        if server_exe is None:
            return None

        resolved = str(model_path.resolve())
        if cls._proc is not None and cls._proc.poll() is None and cls._loaded_path == resolved:
            return f"http://127.0.0.1:{cls._port}"

        cls._stop_server_unlocked()

        port = _find_free_port()
        api_key = secrets.token_hex(24)
        cpu_count = os.cpu_count() or 4
        # Nicht alle Kerne voll auslasten, damit das System beim Batch-Scannen flüssig bleibt
        n_threads = max(2, min(max(2, cpu_count - 2), 8))
        parallel_slots = recommended_llama_parallel_slots(cpu_count=cpu_count)
        ctx_total = 2048 * parallel_slots

        cmd = [
            str(server_exe),
            "-m", resolved,
            "--host", "127.0.0.1",
            "--port", str(port),
            "--api-key", api_key,
            "--parallel", str(parallel_slots),
            "-c", str(ctx_total),
            "-b", "256",
            "-t", str(n_threads),
            "-ngl", "0",
            "--reasoning-budget", "0",
            "--no-webui",
        ]

        popen_kwargs: dict[str, Any] = {
            "cwd": str(server_exe.parent),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            create_no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            below_normal = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
            popen_kwargs["creationflags"] = create_no_win | below_normal
        else:
            popen_kwargs["preexec_fn"] = _lower_posix_priority

        env = os.environ.copy()
        if sys.platform != "win32":
            existing_ld = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = f"{server_exe.parent}:{existing_ld}" if existing_ld else str(server_exe.parent)
            popen_kwargs["env"] = env

        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except OSError:
            return None

        base_url = f"http://127.0.0.1:{port}"
        auth_headers = {"Authorization": f"Bearer {api_key}"}
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return None
            try:
                r = _LOCAL_SESSION.get(f"{base_url}/health", headers=auth_headers, timeout=1.0)
                if r.status_code == 200:
                    cls._proc = proc
                    cls._port = port
                    cls._loaded_path = resolved
                    cls._api_key = api_key
                    cls._parallel_slots = parallel_slots
                    cls._slot_sem = threading.Semaphore(parallel_slots)
                    cls._last_used_monotonic = time.monotonic()
                    return base_url
            except Exception:
                pass
            time.sleep(0.15)

        # Timeout -> aufräumen
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        return None

    @classmethod
    def _acquire_server(cls, model_path: Path) -> tuple[str, str, threading.Semaphore] | None:
        with cls._lock:
            base_url = cls._ensure_server_running(model_path)
            if not base_url:
                return None
            cls._in_flight += 1
            cls._last_used_monotonic = time.monotonic()
            return base_url, cls._api_key, cls._slot_sem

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
        resp.raise_for_status()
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
    ) -> str | None:
        """Fasst einen Titel oder (bei from_abstract_only=True) direkt das Abstract auf <= max_length Zeichen zusammen."""
        model_path = resolve_model_path(custom_model_path)
        if not is_runtime_ready() or not is_model_ready(str(model_path)):
            return None

        target_budget = max(24, int(max_length))
        max_words = max(5, min(11, target_budget // 8))
        abstract_mode = bool(from_abstract_only and abstract.strip())
        lang_probe = abstract if abstract_mode else (title or abstract)
        is_german = _looks_german(lang_probe)
        lang_rule = (
            "- LANGUAGE: The source text is GERMAN. Write the output STRICTLY in GERMAN. NEVER translate to English!"
            if is_german
            else "- Keep the exact original language of the paper (NEVER translate)."
        )

        if abstract_mode:
            system_prompt = (
                "You write a short, descriptive filename title summarizing the core scientific content of a paper's abstract.\n"
                "Rules:\n"
                f"- Keep it VERY SHORT: {max_words - 2} to {max_words} words, STRICTLY under {target_budget} characters.\n"
                "- Output ONLY the descriptive filename title on ONE line. No quotes, no labels, no trailing period.\n"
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
                f"Descriptive filename title from abstract ({lang_reminder}{max_words - 2}-{max_words} words, max {target_budget} chars):"
            )
        else:
            system_prompt = (
                "You write very short, faithful filename titles for scientific papers and books.\n"
                "Rules:\n"
                f"- Keep it VERY SHORT: {max_words - 2} to {max_words} words, STRICTLY under {target_budget} characters.\n"
                "- Output ONLY the short title on ONE line. No quotes, no labels, no trailing period.\n"
                "- Stay STRICTLY faithful to the original title and abstract. NEVER invent details.\n"
                "- Keep key terms/variables (use standard abbreviations like CO2, VOCs, MFL, MRI when natural).\n"
                f"{lang_rule}\n"
                "- Never use characters invalid in filenames (: / \\ * ? \" < > |).\n"
                "Example EN: Do carbon dioxide, volatile organic compounds and atmospheric pressure affect cognitive performance in indoor environments? Results of a large-scale experiment with simulated flights -> CO2, VOCs and pressure effects on cognition in flights\n"
                "Example DE: Über die von der molekularkinetischen Theorie der Wärme geforderte Bewegung von in ruhenden Flüssigkeiten suspendierten Teilchen -> Molekularkinetische Theorie suspendierter Teilchen in Flüssigkeiten"
            )
            user_parts = [f"Full title: {title}"]
            if keywords:
                kw_str = ", ".join(k.strip() for k in keywords[:6] if k.strip())
                if kw_str:
                    user_parts.append(f"Keywords: {kw_str}")
            if use_abstract and abstract.strip():
                user_parts.append(f"Abstract: {_truncate_abstract(abstract, 750)}")
            lang_reminder = "in GERMAN, " if is_german else ""
            user_parts.append(
                f"Short filename title ({lang_reminder}{max_words - 2}-{max_words} words, max {target_budget} chars):"
            )
        user_prompt = "\n".join(user_parts)

        acquired = cls._acquire_server(model_path)
        if not acquired:
            return None
        base_url, api_key, slot_sem = acquired
        try:
            with slot_sem:
                messages = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ]
                raw = cls._chat_completion(base_url, messages, max_tokens=44, api_key=api_key)
                result = _clean_llm_output(raw)

                if result and len(result) > target_budget:
                    messages.append({"role": "assistant", "content": result})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"That was {len(result)} characters, which exceeds the limit. "
                                f"Rewrite it shorter so it is STRICTLY <= {target_budget} characters. "
                                "Output ONLY the shortened title."
                            ),
                        }
                    )
                    raw2 = cls._chat_completion(base_url, messages, max_tokens=36, api_key=api_key)
                    result2 = _clean_llm_output(raw2)
                    if result2 and len(result2) < len(result):
                        result = result2

                if result and len(result) >= 8:
                    return result
        except Exception:
            return None
        finally:
            cls._release_server()

        return None

    @classmethod
    def extract_metadata_from_text(
        cls,
        front_text: str,
        *,
        page_count: int = 0,
        hint_doc_type: str = "",
        custom_model_path: str = "",
    ) -> dict[str, str] | None:
        """Extrahiert fehlende Metadaten (Paper oder Buch) lokal via Qwen3.5-2B als strukturiertes JSON."""
        model_path = resolve_model_path(custom_model_path)
        if not front_text or not front_text.strip():
            return None
        if not is_runtime_ready() or not is_model_ready(str(model_path)):
            return None

        excerpt = front_text.strip()[:2800]
        system_prompt = (
            "You extract bibliographic metadata from OCR/text of the first pages of a scientific PDF "
            "(either a journal paper or a textbook/book).\n"
            "Return ONLY a single valid JSON object with these exact string keys:\n"
            '{"doc_type": "paper" or "book", "year": "", "author": "", "journal": "", '
            '"volume": "", "pages": "", "edition": "", "title": ""}\n'
            "Rules:\n"
            "- Use empty string \"\" for any field not clearly present in the text. NEVER invent values.\n"
            "- year: 4-digit PUBLICATION or COPYRIGHT year (NOT the Received date and NOT a scan date).\n"
            "- author: For papers, ONLY the first author's surname (e.g. \"Gregory\", \"de Gennes\"). "
            "For books with 1 or 3+ authors (or 'Edited by ...' editors), first author's/editor's surname; "
            "for 2-author books, \"Author1-Author2\" (e.g. \"Bergmann-Schaefer\", \"Butt-Kappl\", \"Happel-Brenner\"). "
            "NEVER put publishers, universities, research schools, subtitles, or corrupted text as author.\n"
            "- journal: Full or abbreviated journal name (empty for books).\n"
            "- volume: Volume number only, e.g. \"83\" (empty for books).\n"
            "- pages: Page range or article ID, e.g. \"138-145\" or \"114809\" (empty for books).\n"
            "- edition: Only for books with edition >= 2, as number only e.g. \"2\" or \"3\" (empty for 1st edition or papers).\n"
            "- title: Clean full MAIN title of the paper or book (NEVER a publisher name like Wiley-VCH, Springer, or Elsevier; fix obvious OCR spacing if needed).\n"
            "- Output ONLY raw JSON, no markdown code fences, no explanation."
        )

        hint_line = f"PDF page count: {page_count}."
        if hint_doc_type:
            hint_line += f" Suspected type: {hint_doc_type}."
        user_prompt = f"{hint_line}\n\nExtracted PDF front-matter text:\n{excerpt}\n\nJSON:"

        acquired = cls._acquire_server(model_path)
        if not acquired:
            return None
        base_url, api_key, slot_sem = acquired
        try:
            with slot_sem:
                payload: dict[str, Any] = {
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.0,
                    "max_tokens": 220,
                    "chat_template_kwargs": {"enable_thinking": False},
                }
                headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
                resp = _LOCAL_SESSION.post(
                    f"{base_url}/v1/chat/completions",
                    json=payload,
                    headers=headers,
                    timeout=35.0,
                )
                resp.raise_for_status()
                raw = str(resp.json()["choices"][0]["message"].get("content") or "")
                return _parse_llm_metadata_json(raw)
        except Exception:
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
    for key in ("doc_type", "year", "author", "journal", "volume", "pages", "edition", "title"):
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

    if result["doc_type"].lower() not in ("paper", "book"):
        result["doc_type"] = ""
    else:
        result["doc_type"] = result["doc_type"].lower()

    return result


atexit.register(LocalTitleLLM.unload)
