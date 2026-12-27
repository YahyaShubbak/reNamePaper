"""Konfiguration, Persistenz für Einstellungen, Journal-Kürzel und Warteschlange."""

from __future__ import annotations

from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import re
import shutil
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


def get_shared_models_dir() -> Path:
    """Gemeinsamer Ordner für KI-Modelle, damit keines doppelt auf der Platte liegt (Healthpy nutzt denselben)."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", "").strip() or Path.home() / ".local" / "share")
    return base / "models"


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # ValueError: ungültiges JSON oder kein UTF-8
        return default


def _backup_file(path: Path) -> Path | None:
    """Kopiert eine unlesbare Datei nach `<name>.bak` (bzw. `.bak2`, …), ohne ältere Sicherungen zu ersetzen."""
    content = path.read_bytes()
    for n in range(1, 100):
        backup = path.with_name(f"{path.name}.bak{n if n > 1 else ''}")
        if not backup.exists():
            shutil.copy2(path, backup)
            return backup
        if backup.read_bytes() == content:
            return backup
    return None


# Erlaubte Bereiche für Zahlenwerte in settings.json
_NUMBER_RANGES: dict[str, tuple[float, float]] = {
    "max_title_length": (30, 160),
    "crossref_timeout": (1.0, 120.0),
    "retry_interval_ms": (250, 60_000),
}


def _is_valid_setting(key: str, value: Any, default: Any) -> bool:
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, (int, float)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return False
        if isinstance(default, int) and not isinstance(value, int):
            return False
        low, high = _NUMBER_RANGES.get(key, (-math.inf, math.inf))
        return low <= value <= high
    return isinstance(value, type(default))


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        try:
            content = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:  # Linux erlaubt Dateinamen, die kein gültiges UTF-8 sind
            content = json.dumps(data, indent=2).encode("ascii")
        tmp.write_bytes(content)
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
        self._doi_cache: dict[str, dict[str, Any]] | None = None
        self.config_dir = config_dir or get_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.settings_path = self.config_dir / "settings.json"
        self.journals_path = self.config_dir / "custom_journals.json"
        self.pending_path = self.config_dir / "pending_renames.json"
        self.doi_cache_path = self.config_dir / "doi_cache.json"
        # Beim Laden gefundene unlesbare Dateien: Originalname -> Name der Sicherung ("" = Sicherung gescheitert)
        self.damaged_files: dict[str, str] = {}

    def _load_user_file(self, path: Path, default: Any) -> Any:
        """Lädt eine vom Nutzer gepflegte Datei. Ist sie unlesbar, wird sie gesichert, bevor sie ersetzt werden kann."""
        missing = object()
        raw = _load_json(path, missing)
        if raw is not missing and isinstance(raw, type(default)):
            return raw
        if path.is_file() and path.name not in self.damaged_files:
            try:
                backup = _backup_file(path)
            except OSError:
                backup = None
            self.damaged_files[path.name] = backup.name if backup else ""
        return default

    def load_settings(self) -> AppSettings:
        raw = self._load_user_file(self.settings_path, {})
        defaults = asdict(AppSettings())
        # Ungültige Werte fallen einzeln auf den Standard zurück
        valid = {k: raw[k] for k, d in defaults.items() if k in raw and _is_valid_setting(k, raw[k], d)}
        return self._migrate_legacy_model(AppSettings(**valid))

    def _migrate_legacy_model(self, settings: AppSettings) -> AppSettings:
        """Stellt Qwen3.5-2B auf Gemma 4 E2B um, ohne die KI bis zum neuen Download abzuschalten."""
        if settings.local_llm_model != _LEGACY_MODEL_KEY:
            return settings
        settings.local_llm_model = _SUCCESSOR_MODEL_KEY
        legacy_file = self.config_dir / "models" / _LEGACY_MODEL_FILENAME
        custom = settings.local_llm_model_path.strip()
        if custom and Path(custom) != legacy_file:
            return settings
        successor_dirs = (legacy_file.parent, get_shared_models_dir())
        has_successor = any((folder / _SUCCESSOR_MODEL_FILENAME).is_file() for folder in successor_dirs)
        keep_legacy = legacy_file.is_file() and not has_successor
        settings.local_llm_model_path = str(legacy_file) if keep_legacy else ""
        return settings

    def save_settings(self, settings: AppSettings) -> None:
        with self._io_lock:
            _save_json(self.settings_path, asdict(settings))

    def load_custom_journals(self) -> dict[str, str]:
        with self._io_lock:
            raw = self._load_user_file(self.journals_path, {})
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
        raw = self._load_user_file(self.pending_path, [])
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

    def _doi_cache_unlocked(self) -> dict[str, dict[str, Any]]:
        # Nur einmal lesen: Jede analysierte PDF fragt hier nach
        if self._doi_cache is None:
            raw = _load_json(self.doi_cache_path, {})
            self._doi_cache = raw if isinstance(raw, dict) else {}
        return self._doi_cache

    def load_doi_cache(self) -> dict[str, dict[str, Any]]:
        with self._io_lock:
            return dict(self._doi_cache_unlocked())

    def save_doi_cache_entry(self, doi: str, payload: dict[str, Any]) -> None:
        key = doi.lower().strip()
        with self._io_lock:
            cache = self._doi_cache_unlocked()
            # Neu einfügen, damit häufig aktualisierte Einträge nicht als älteste herausfallen
            cache.pop(key, None)
            # Cache moderat halten (max. 1000 Einträge)
            while len(cache) >= 1000:
                cache.pop(next(iter(cache)))
            cache[key] = payload
            _save_json(self.doi_cache_path, cache)
