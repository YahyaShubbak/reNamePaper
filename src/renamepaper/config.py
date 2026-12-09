"""Konfiguration, Persistenz für Einstellungen, Journal-Kürzel und Warteschlange."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
from typing import Any

from .models import AppSettings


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
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class ConfigStore:
    """Verwaltet lokale JSON-Dateien für Einstellungen, Journal-Kürzel, Cache und Warteschlange."""

    def __init__(self, config_dir: Path | None = None) -> None:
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
            return AppSettings(**filtered)
        except TypeError:
            return AppSettings()

    def save_settings(self, settings: AppSettings) -> None:
        _save_json(self.settings_path, asdict(settings))

    def load_custom_journals(self) -> dict[str, str]:
        raw = _load_json(self.journals_path, {})
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.items() if str(k).strip() and str(v).strip()}

    def save_custom_journals(self, mapping: dict[str, str]) -> None:
        cleaned = {k.strip(): v.strip() for k, v in mapping.items() if k.strip() and v.strip()}
        _save_json(self.journals_path, cleaned)

    def set_custom_journal(self, full_name: str, abbreviation: str) -> dict[str, str]:
        mapping = self.load_custom_journals()
        if full_name.strip() and abbreviation.strip():
            mapping[full_name.strip()] = abbreviation.strip()
            self.save_custom_journals(mapping)
        return mapping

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
        _save_json(self.pending_path, entries)

    def load_doi_cache(self) -> dict[str, dict[str, Any]]:
        raw = _load_json(self.doi_cache_path, {})
        if not isinstance(raw, dict):
            return {}
        return raw

    def save_doi_cache_entry(self, doi: str, payload: dict[str, Any]) -> None:
        cache = self.load_doi_cache()
        # Cache moderat halten (max. 1000 Einträge)
        if len(cache) >= 1000:
            oldest_key = next(iter(cache))
            cache.pop(oldest_key, None)
        cache[doi.lower().strip()] = payload
        _save_json(self.doi_cache_path, cache)
