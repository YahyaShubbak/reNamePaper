"""Integriertes lokales Sprachmodell (Qwen3.5-2B GGUF, non-thinking) ohne Ollama."""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import re
import threading
from typing import Any

import requests

from .config import get_config_dir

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


def get_default_model_path() -> Path:
    """Standard-Speicherpfad für das lokale GGUF-Modell in %APPDATA%\\RenamePaper\\models."""
    models_dir = get_config_dir() / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    return models_dir / MODEL_FILENAME


def resolve_model_path(custom_path: str = "") -> Path:
    """Gibt den aktiven Modellpfad zurück (nutzerdefiniert oder Standardpfad)."""
    if custom_path and custom_path.strip():
        return Path(custom_path.strip())
    return get_default_model_path()


def is_llama_cpp_available() -> bool:
    """Prüft, ob llama-cpp-python in der aktuellen Umgebung importierbar ist."""
    try:
        import llama_cpp  # noqa: F401
        return True
    except Exception:
        return False


def is_model_ready(custom_path: str = "") -> bool:
    """Prüft, ob die GGUF-Modelldatei vorhanden und vollständig ist."""
    path = resolve_model_path(custom_path)
    try:
        return path.is_file() and path.stat().st_size >= MODEL_MIN_VALID_BYTES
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


def download_model(
    target_path: Path | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    url: str = MODEL_DOWNLOAD_URL,
) -> Path:
    """Lädt das Qwen3.5-2B GGUF-Modell sicher (inkl. Resume) herunter."""
    dest = Path(target_path) if target_path else get_default_model_path()
    dest.parent.mkdir(parents=True, exist_ok=True)

    if dest.is_file() and dest.stat().st_size >= MODEL_MIN_VALID_BYTES:
        size = dest.stat().st_size
        if progress_callback:
            progress_callback(size, size)
        return dest

    part_path = dest.with_suffix(dest.suffix + ".part")
    existing_bytes = part_path.stat().st_size if part_path.is_file() else 0

    headers = {"User-Agent": "RenamePaper/1.1"}
    if existing_bytes > 0:
        headers["Range"] = f"bytes={existing_bytes}-"

    with requests.get(url, headers=headers, stream=True, allow_redirects=True, timeout=30) as resp:
        if resp.status_code == 416:
            if existing_bytes >= MODEL_MIN_VALID_BYTES:
                part_path.replace(dest)
                if progress_callback:
                    progress_callback(existing_bytes, existing_bytes)
                return dest
            part_path.unlink(missing_ok=True)
            return download_model(dest, progress_callback, cancel_check, url)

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

    final_size = part_path.stat().st_size
    if final_size < MODEL_MIN_VALID_BYTES:
        part_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Heruntergeladene Datei ist zu klein ({final_size / (1024 * 1024):.1f} MB). "
            "Download war vermutlich unvollständig."
        )

    part_path.replace(dest)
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
    # Sicherheitsnetz: evtl. doch generierte <think>...</think>-Blöcke entfernen
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw_text, flags=re.I)
    cleaned = re.sub(r"<think>[\s\S]*$", "", cleaned, flags=re.I)
    cleaned = cleaned.replace("<|im_end|>", "").strip()

    # Erste nicht-leere Zeile wählen
    line = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
    # Eventuelle Labels wie "Short title:" entfernen
    line = re.sub(
        r"^(?:short\s+title|title|summary|filename|kurztitel|titel)\s*[:\-]\s*",
        "",
        line,
        flags=re.I,
    )
    line = line.strip('"\'`*•- ')
    # Auf Windows verbotene Zeichen bereinigen
    line = line.replace(":", " ").replace("/", "-").replace("\\", "-")
    line = re.sub(r'[<>"|?*]', "", line)
    line = re.sub(r"\s+", " ", line).strip()
    if line.endswith(".") and not re.search(r"\b[A-Z]\.$", line):
        line = line[:-1].rstrip()
    return line


def _build_qwen3_non_thinking_prompt(messages: list[dict[str, str]]) -> str:
    """Erzeugt das offizielle Qwen3 / Qwen3.5 ChatML-Prompt mit deaktiviertem Thinking-Modus.

    Durch das Vorbefüllen von `<think>\\n\\n</think>\\n\\n` antwortet Qwen3.5 direkt ohne
    zeitaufwändige interne Gedankengänge.
    """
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


def _is_qwen3_family(llm: Any, model_path: Path) -> bool:
    """Prüft, ob das geladene Modell zur Qwen3/Qwen3.5-Familie gehört (mit Thinking-Tag-Template)."""
    meta = getattr(llm, "metadata", None)
    if isinstance(meta, dict):
        arch = str(meta.get("general.architecture", "")).lower()
        name = str(meta.get("general.name", "")).lower()
        if arch.startswith("qwen3") or "qwen3" in name or "qwen 3" in name:
            return True
    fname = model_path.name.lower()
    return "qwen3" in fname or "qwen-3" in fname


class LocalTitleLLM:
    """Thread-sicherer Singleton-Wrapper um Qwen3.5-2B (llama-cpp-python)."""

    _lock = threading.Lock()
    _llm: Any = None
    _loaded_path: str = ""

    @classmethod
    def _ensure_loaded(cls, model_path: Path) -> Any:
        from llama_cpp import Llama

        resolved = str(model_path.resolve())
        if cls._llm is not None and cls._loaded_path == resolved:
            return cls._llm

        if cls._llm is not None:
            cls._llm = None
            cls._loaded_path = ""

        cpu_count = os.cpu_count() or 4
        n_threads = max(2, min(cpu_count, 8))

        cls._llm = Llama(
            model_path=resolved,
            n_ctx=1024,
            n_threads=n_threads,
            n_batch=256,
            n_gpu_layers=0,
            verbose=False,
        )
        cls._loaded_path = resolved
        return cls._llm

    @classmethod
    def unload(cls) -> None:
        """Gibt das geladene Modell aus dem Arbeitsspeicher frei."""
        with cls._lock:
            cls._llm = None
            cls._loaded_path = ""

    @classmethod
    def _generate_once(
        cls,
        llm: Any,
        model_path: Path,
        messages: list[dict[str, str]],
        max_tokens: int,
    ) -> str:
        if _is_qwen3_family(llm, model_path):
            prompt = _build_qwen3_non_thinking_prompt(messages)
            resp = llm(
                prompt,
                temperature=0.1,
                top_p=0.9,
                repeat_penalty=1.05,
                max_tokens=max_tokens,
                stop=["<|im_end|>", "\n"],
                echo=False,
            )
            return str(resp["choices"][0]["text"])

        resp = llm.create_chat_completion(
            messages=messages,
            temperature=0.1,
            top_p=0.9,
            max_tokens=max_tokens,
            stop=["\n"],
        )
        return str(resp["choices"][0]["message"]["content"])

    @classmethod
    def summarize_title(
        cls,
        title: str,
        *,
        abstract: str = "",
        keywords: list[str] | None = None,
        max_length: int = 70,
        use_abstract: bool = True,
        custom_model_path: str = "",
    ) -> str | None:
        """Fasst einen langen wissenschaftlichen Titel (optional mit Abstract) auf <= max_length Zeichen zusammen."""
        model_path = resolve_model_path(custom_model_path)
        if not is_llama_cpp_available() or not is_model_ready(str(model_path)):
            return None

        target_budget = max(24, int(max_length))
        soft_budget = max(24, target_budget - 4)

        system_prompt = (
            "You create ultra-concise, informative short titles for scientific PDF filenames.\n"
            "Rules:\n"
            f"- STRICT MAXIMUM LENGTH: {target_budget} characters (aim for {soft_budget} characters or fewer).\n"
            "- Output ONLY the shortened title on a single line. No quotes, no prefix, no explanation, no trailing period.\n"
            "- Capture the core topic, key variables/objects, and main effect or experimental context.\n"
            "- Use standard scientific abbreviations when helpful (e.g., CO2, VOCs, MRI, AI, ML, DNA, MFL).\n"
            "- Keep the same language as the original title (English or German).\n"
            "- Never use characters forbidden in Windows filenames (: / \\ * ? \" < > |)."
        )

        user_parts = [f"Full title: {title}"]
        if keywords:
            kw_str = ", ".join(k.strip() for k in keywords[:6] if k.strip())
            if kw_str:
                user_parts.append(f"Keywords: {kw_str}")
        if use_abstract and abstract.strip():
            user_parts.append(f"Abstract: {_truncate_abstract(abstract, 850)}")
        user_parts.append(
            f"Write ONE concise filename-safe title summarizing this paper in AT MOST {target_budget} characters:"
        )
        user_prompt = "\n".join(user_parts)

        with cls._lock:
            try:
                llm = cls._ensure_loaded(model_path)
                messages = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ]
                raw = cls._generate_once(llm, model_path, messages, max_tokens=42)
                result = _clean_llm_output(raw)

                # Einmaliger kompakter Korrekturlauf, falls das Modell das Zeichenlimit leicht überschritten hat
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
                    raw2 = cls._generate_once(llm, model_path, messages, max_tokens=36)
                    result2 = _clean_llm_output(raw2)
                    if result2 and len(result2) < len(result):
                        result = result2

                if result and len(result) >= 8:
                    return result
            except Exception:
                return None

        return None
