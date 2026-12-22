"""Konfiguration, Persistenz für Einstellungen, Journal-Kürzel und Warteschlange."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import sys
import threading
from typing import Any
import uuid

from .models import AppSettings

# Früheres Standardmodell (bis v0.11.1) und sein Nachfolger
_LEGACY_MODEL_KEY = "qwen3.5-2b"
_LEGACY_MODEL_FILENAME = "Qwen3.5-2B-Q4_K_M.gguf"
_SUCCESSOR_MODEL_KEY = "gemma-4-e2b"
_SUCCESSOR_MODEL_FILENAME = "gemma-4-E2B-it-Q4_K_M.gguf"


def get_config_dir() -> Path:
    """Gibt das plattformspezifische Konfigurations-/Datenverzeichnis für RenamePaper zurück."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = (Path(appdata) / "RenamePaper") if appdata else (Path.home() / ".renamepaper")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "RenamePaper"
    else:
        xdg_data = os.environ.get("XDG_DATA_HOME")
        if xdg_data and xdg_data.strip():
            base = Path(xdg_data.strip()) / "renamepaper"
        else:
            base = Path.home() / ".local" / "share" / "renamepaper"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class ConfigStore:
    """Verwaltet lokale JSON-Dateien für Einstellungen, Journal-Kürzel, Cache und Warteschlange."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self._io_lock = threading.Lock()
        self.config_dir = config_dir or get_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.settings_path = self.config_dir / "settings.json"
        self.journals_path = self.config_dir / "custom_journals.json"
        self.pending_path = self.config_dir / "pending_renames.json"
        self.doi_cache_path = self.config_dir / "doi_cache.json"

    def load_settings(self) -> AppSettings:
        raw = _load_json(self.settings_path, {})
        if not isinstance(raw, dict):
            return AppSettings()
        defaults = asdict(AppSettings())
        filtered = {k: raw[k] for k in defaults if k in raw}
        try:
            return self._migrate_legacy_model(AppSettings(**filtered))
        except TypeError:
            return AppSettings()

    def _migrate_legacy_model(self, settings: AppSettings) -> AppSettings:
        """Stellt Qwen3.5-2B auf Gemma 4 E2B um, ohne die KI bis zum neuen Download abzuschalten."""
        if settings.local_llm_model != _LEGACY_MODEL_KEY:
            return settings
        settings.local_llm_model = _SUCCESSOR_MODEL_KEY
        models_dir = self.config_dir / "models"
        legacy_file = models_dir / _LEGACY_MODEL_FILENAME
        custom = settings.local_llm_model_path.strip()
        if custom and Path(custom) != legacy_file:
            return settings
        keep_legacy = legacy_file.is_file() and not (models_dir / _SUCCESSOR_MODEL_FILENAME).is_file()
        settings.local_llm_model_path = str(legacy_file) if keep_legacy else ""
        return settings

    def save_settings(self, settings: AppSettings) -> None:
        with self._io_lock:
            _save_json(self.settings_path, asdict(settings))

    def load_custom_journals(self) -> dict[str, str]:
        with self._io_lock:
            raw = _load_json(self.journals_path, {})
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.items() if str(k).strip() and str(v).strip()}

    def save_custom_journals(self, mapping: dict[str, str]) -> None:
        cleaned = {k.strip(): v.strip() for k, v in mapping.items() if k.strip() and v.strip()}
        with self._io_lock:
            _save_json(self.journals_path, cleaned)

    def set_custom_journal(self, full_name: str, abbreviation: str) -> dict[str, str]:
        mapping = self.load_custom_journals()
        full_clean = re.sub(r"\s+", " ", (full_name or "").strip())
        abbr_clean = re.sub(r"\s+", " ", (abbreviation or "").strip())
        if full_clean and abbr_clean:
            # Existierenden Key gleicher Schreibweise (case-insensitive) aktualisieren statt duplizieren
            norm_target = full_clean.lower().replace("&amp;", "&")
            existing_key = next(
                (k for k in mapping if re.sub(r"\s+", " ", k.strip().lower()).replace("&amp;", "&") == norm_target),
                None,
            )
            if existing_key is not None and existing_key != full_clean:
                mapping.pop(existing_key, None)
            mapping[full_clean] = abbr_clean
            self.save_custom_journals(mapping)
        return mapping

    def add_journal_if_missing(
        self,
        full_name: str,
        abbreviation: str,
        existing: dict[str, str] | None = None,
    ) -> tuple[dict[str, str], bool]:
        """Nimmt ein neu erkanntes Journal automatisch in die Liste auf, ohne Nutzer-Einträge zu überschreiben."""
        mapping = dict(existing) if existing is not None else self.load_custom_journals()
        full_clean = re.sub(r"\s+", " ", (full_name or "").strip())
        abbr_clean = re.sub(r"\s+", " ", (abbreviation or "").strip())
        if len(full_clean) < 2 or not abbr_clean:
            return mapping, False
        norm_target = full_clean.lower().replace("&amp;", "&")
        for k in mapping:
            if re.sub(r"\s+", " ", k.strip().lower()).replace("&amp;", "&") == norm_target:
                return mapping, False
        mapping[full_clean] = abbr_clean
        self.save_custom_journals(mapping)
        return mapping, True

    def load_pending_renames(self) -> list[dict[str, str]]:
        raw = _load_json(self.pending_path, [])
        if not isinstance(raw, list):
            return []
        result: list[dict[str, str]] = []
        for entry in raw:
            if isinstance(entry, dict) and entry.get("source") and entry.get("target"):
                result.append(
                    {
                        "source": str(entry["source"]),
                        "target": str(entry["target"]),
                    }
                )
        return result

    def save_pending_renames(self, entries: list[dict[str, str]]) -> None:
        with self._io_lock:
            _save_json(self.pending_path, entries)

    def load_doi_cache(self) -> dict[str, dict[str, Any]]:
        with self._io_lock:
            raw = _load_json(self.doi_cache_path, {})
        if not isinstance(raw, dict):
            return {}
        return raw

    def save_doi_cache_entry(self, doi: str, payload: dict[str, Any]) -> None:
        with self._io_lock:
            cache = _load_json(self.doi_cache_path, {})
            if not isinstance(cache, dict):
                cache = {}
            # Cache moderat halten (max. 1000 Einträge)
            if len(cache) >= 1000:
                oldest_key = next(iter(cache))
                cache.pop(oldest_key, None)
            cache[doi.lower().strip()] = payload
            _save_json(self.doi_cache_path, cache)
