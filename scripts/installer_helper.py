"""Hilfsskript fuer install.bat / install.sh: konfliktfreie Paket-Updates pruefen & Qwen3.5-2B-Modell laden."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS_FILE = REPO_ROOT / "requirements.txt"


def _run_pip(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pip", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def get_installed_packages() -> dict[str, tuple[str, str]]:
    """Gibt {normalized_name: (display_name, version)} fuer alle Pakete in .venv zurueck."""
    res = _run_pip(["list", "--format=json"])
    if res.returncode != 0:
        return {}
    try:
        items = json.loads(res.stdout)
    except json.JSONDecodeError:
        return {}
    result: dict[str, tuple[str, str]] = {}
    for entry in items:
        name = str(entry.get("name", ""))
        ver = str(entry.get("version", ""))
        if name:
            result[name.lower().replace("_", "-")] = (name, ver)
    return result


def get_outdated_packages() -> dict[str, tuple[str, str, str]]:
    """Gibt {norm_name: (display_name, current_ver, latest_ver)} laut pip list --outdated zurueck."""
    res = _run_pip(["list", "--outdated", "--format=json"])
    if res.returncode != 0:
        return {}
    try:
        items = json.loads(res.stdout)
    except json.JSONDecodeError:
        return {}
    out: dict[str, tuple[str, str, str]] = {}
    for entry in items:
        name = str(entry.get("name", ""))
        cur = str(entry.get("version", ""))
        lat = str(entry.get("latest_version", ""))
        if name and cur != lat:
            out[name.lower().replace("_", "-")] = (name, cur, lat)
    return out


def plan_safe_updates() -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]], str]:
    """Berechnet mit pips Abhaengigkeits-Resolver, welche Pakete konfliktfrei updatebar sind.

    Rueckgabe: (safe_updates, held_back, error_msg)
    Jeder Eintrag ist (paketname, alte_version, neue_version).
    """
    installed = get_installed_packages()
    outdated = get_outdated_packages()

    # Dry-Run mit pip-Resolver gegen requirements.txt (respektiert ALLE Abhaengigkeits-Constraints)
    res = _run_pip(
        [
            "install",
            "--dry-run",
            "--quiet",
            "--upgrade",
            "--upgrade-strategy",
            "eager",
            "--report",
            "-",
            "-r",
            str(REQUIREMENTS_FILE),
        ]
    )
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "Unbekannter pip-Fehler").strip()
        return [], [], err

    # JSON-Report aus stdout extrahieren (falls Hinweise davor stehen)
    stdout = res.stdout.strip()
    json_start = stdout.find("{")
    if json_start == -1:
        return [], [], "Konnte pip-Report nicht lesen."

    try:
        report = json.loads(stdout[json_start:])
    except json.JSONDecodeError as exc:
        return [], [], f"Ungueltiger pip-Report: {exc}"

    safe_updates: list[tuple[str, str, str]] = []
    planned_keys: set[str] = set()

    for item in report.get("install", []):
        meta = item.get("metadata") or {}
        name = str(meta.get("name") or "")
        new_ver = str(meta.get("version") or "")
        if not name or not new_ver:
            continue
        key = name.lower().replace("_", "-")
        planned_keys.add(key)
        if key in installed:
            disp_name, cur_ver = installed[key]
            if cur_ver != new_ver:
                safe_updates.append((disp_name, cur_ver, new_ver))
        else:
            safe_updates.append((name, "(neu)", new_ver))

    # Pakete, die laut PyPI neuer waeren, aber vom Resolver wegen Abhaengigkeiten zurueckgehalten wurden
    held_back: list[tuple[str, str, str]] = []
    for key, (disp_name, cur_ver, latest_ver) in sorted(outdated.items()):
        if key == "renamepaper":
            continue
        if key not in planned_keys:
            held_back.append((disp_name, cur_ver, latest_ver))

    safe_updates.sort(key=lambda t: t[0].lower())
    return safe_updates, held_back, ""


def cmd_check_updates() -> int:
    print("Pruefe installierte Pakete und Abhaengigkeiten (pip Resolver Dry-Run)...")
    safe_updates, held_back, err = plan_safe_updates()
    if err:
        print(f"[WARNUNG] Update-Pruefung fehlgeschlagen: {err}")
        return 2

    if safe_updates:
        print("")
        print("Folgende Pakete lassen sich problemlos ohne Abhaengigkeitskonflikte aktualisieren:")
        for name, old_v, new_v in safe_updates:
            print(f"  - {name}: {old_v}  ->  {new_v}")
    else:
        print("[OK] Alle Pakete sind bereits auf dem neuesten konfliktfreien Stand.")

    if held_back:
        print("")
        print("Zurueckgehalten (wuerden Abhaengigkeiten verletzen oder sind nicht direkt benoetigt):")
        for name, cur_v, lat_v in held_back:
            print(f"  - {name}: bleibt bei {cur_v} (verfuegbar: {lat_v})")

    # Exit-Code 10 = Updates verfuegbar, 0 = alles aktuell
    return 10 if safe_updates else 0


def cmd_apply_updates() -> int:
    print("Installiere konfliktfreie Paket-Updates...")
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--upgrade",
            "--upgrade-strategy",
            "eager",
            "-r",
            str(REQUIREMENTS_FILE),
        ]
    )
    if res.returncode != 0:
        print("[FEHLER] Update fehlgeschlagen.")
        return res.returncode

    print("Pruefe Paket-Integritaet (pip check)...")
    chk = _run_pip(["check"])
    if chk.returncode != 0:
        print("[WARNUNG] pip check meldet Hinweise:")
        print(chk.stdout)
        print(chk.stderr)
        return 1
    print("[OK] Alle Abhaengigkeiten sind konsistent (keine Konflikte).")
    return 0


def cmd_model_status() -> int:
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from renamepaper.local_llm import (
        MODEL_DISPLAY_NAME,
        get_llama_server_path,
        get_model_size_mb,
        is_model_ready,
        is_runtime_ready,
        resolve_model_path,
    )

    path = resolve_model_path()
    rt_ok = is_runtime_ready()
    mod_ok = is_model_ready()
    if rt_ok and mod_ok:
        size_gb = get_model_size_mb() / 1024.0
        print(f"[OK] KI-Engine & Modell bereit: {MODEL_DISPLAY_NAME} ({size_gb:.2f} GB)")
        print(f"     Engine: {get_llama_server_path()}")
        print(f"     Modell: {path}")
        return 0
    if mod_ok and not rt_ok:
        print(f"[INFO] Modell vorhanden, aber offizielle llama.cpp-Engine (~25 MB) fehlt noch.")
        return 1
    print(f"[INFO] KI-Modell noch nicht heruntergeladen: {MODEL_DISPLAY_NAME}")
    print(f"       Zielpfad: {path}")
    return 1


def cmd_download_model() -> int:
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from renamepaper.local_llm import (
        MODEL_DISPLAY_NAME,
        download_llama_runtime,
        download_model,
        is_runtime_ready,
        resolve_model_path,
    )

    def _make_progress(label: str):
        last_pct = {"v": -1}

        def _progress(downloaded: int, total: int) -> None:
            dl_mb = downloaded / (1024 * 1024)
            if total > 0:
                tot_mb = total / (1024 * 1024)
                pct = min(100, int((downloaded * 100) / total))
                if pct != last_pct["v"]:
                    last_pct["v"] = pct
                    filled = pct // 4
                    bar = "#" * filled + "-" * (25 - filled)
                    print(f"\r  {label} [{bar}] {pct:3d}%  ({dl_mb:6.0f} / {tot_mb:6.0f} MB)", end="", flush=True)
            else:
                print(f"\r  {label} {dl_mb:6.0f} MB", end="", flush=True)

        return _progress

    try:
        if not is_runtime_ready():
            print("1/2 Lade offizielle llama.cpp KI-Engine (~25 MB)...")
            exe = download_llama_runtime(progress_callback=_make_progress("Engine"))
            print(f"\n[OK] KI-Engine bereit: {exe}")

        dest = resolve_model_path()
        print(f"2/2 Pruefe/Lade {MODEL_DISPLAY_NAME} -> {dest}")
        download_model(target_path=dest, progress_callback=_make_progress("Modell"))
        print("")
        print("[OK] KI-Engine und Modell sind einsatzbereit.")
        return 0
    except KeyboardInterrupt:
        print("\n[INFO] Download abgebrochen (Fortschritt in .part gespeichert und spaeter fortsetzbar).")
        return 1
    except Exception as exc:
        print(f"\n[FEHLER] Download fehlgeschlagen: {exc}")
        return 1


def cmd_probe_python() -> int:
    v = sys.version_info
    if (3, 11) <= (v.major, v.minor) <= (3, 14):
        score = v.major * 10000 + v.minor * 100 + v.micro
        print(f"{score};{v.major}.{v.minor}.{v.micro};{sys.executable}")
        return 0
    return 1


def cmd_is_newer(target_ver: str) -> int:
    try:
        target = tuple(int(x) for x in target_ver.strip().split(".")[:3])
    except ValueError:
        return 1
    current = (sys.version_info.major, sys.version_info.minor, sys.version_info.micro)
    return 0 if target > current else 1


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("Verwendung: installer_helper.py [probe-python|is-newer|check-updates|apply-updates|model-status|download-model]")
        return 1
    cmd = argv[1].lower()
    if cmd == "probe-python":
        return cmd_probe_python()
    if cmd == "is-newer" and len(argv) >= 3:
        return cmd_is_newer(argv[2])
    if cmd == "check-updates":
        return cmd_check_updates()
    if cmd == "apply-updates":
        return cmd_apply_updates()
    if cmd == "model-status":
        return cmd_model_status()
    if cmd == "download-model":
        return cmd_download_model()
    print(f"Unbekannter Befehl: {cmd}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
