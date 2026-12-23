"""Helper script for install.bat / install.sh: conflict-free package updates & local AI model download."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
REPO_URL = "https://github.com/YahyaShubbak/reNamePaper"
# Exit code when the user cancels a download (Ctrl+C); stops a multi-model download
EXIT_CANCELLED = 130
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
    """Return {normalized_name: (display_name, version)} for all packages in .venv."""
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
    """Return {norm_name: (display_name, current_ver, latest_ver)} according to pip list --outdated."""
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
    """Use pip's dependency resolver (dry-run) to compute conflict-free package upgrades.

    Returns: (safe_updates, held_back, error_msg)
    Each item is (package_name, old_version, new_version).
    """
    installed = get_installed_packages()
    outdated = get_outdated_packages()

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
        err = (res.stderr or res.stdout or "Unknown pip error").strip()
        return [], [], err

    stdout = res.stdout.strip()
    json_start = stdout.find("{")
    if json_start == -1:
        return [], [], "Could not read pip report."

    try:
        report = json.loads(stdout[json_start:])
    except json.JSONDecodeError as exc:
        return [], [], f"Invalid pip report: {exc}"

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
            safe_updates.append((name, "(new)", new_ver))

    held_back: list[tuple[str, str, str]] = []
    for key, (disp_name, cur_ver, latest_ver) in sorted(outdated.items()):
        if key == "renamepaper":
            continue
        if key not in planned_keys:
            held_back.append((disp_name, cur_ver, latest_ver))

    safe_updates.sort(key=lambda t: t[0].lower())
    return safe_updates, held_back, ""


def cmd_check_updates() -> int:
    print("Checking installed packages and dependencies (pip resolver dry-run)...")
    safe_updates, held_back, err = plan_safe_updates()
    if err:
        print(f"[WARNING] Update check failed: {err}")
        return 2

    if safe_updates:
        print("")
        print("The following packages can be updated safely without dependency conflicts:")
        for name, old_v, new_v in safe_updates:
            print(f"  - {name}: {old_v}  ->  {new_v}")
    else:
        print("[OK] All packages are already at the latest conflict-free versions.")

    if held_back:
        print("")
        print("Held back (would break dependencies or not directly required):")
        for name, cur_v, lat_v in held_back:
            print(f"  - {name}: staying at {cur_v} (available: {lat_v})")

    # Exit code 10 = updates available, 0 = up to date
    return 10 if safe_updates else 0


def cmd_apply_updates() -> int:
    print("Installing conflict-free package updates...")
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
        print("[ERROR] Update failed.")
        return res.returncode

    print("Verifying package consistency (pip check)...")
    chk = _run_pip(["check"])
    if chk.returncode != 0:
        print("[WARNING] pip check reported notices:")
        print(chk.stdout)
        print(chk.stderr)
        return 1
    print("[OK] All dependencies are consistent (no conflicts).")
    return 0


def _resolve_cli_model_key(raw: str | None) -> str:
    val = (raw or "gemma-4-e2b").strip().lower()
    if val in ("4b", "2", "qwen3.5-4b"):
        return "qwen3.5-4b"
    return "gemma-4-e2b"


def cmd_model_status() -> int:
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from renamepaper.config import ConfigStore
    from renamepaper.local_llm import (
        MODEL_CATALOG,
        get_llama_server_path,
        get_model_size_mb,
        is_model_ready,
        is_runtime_ready,
        normalize_model_key,
        resolve_model_path,
    )

    rt_ok = is_runtime_ready()
    active_key = normalize_model_key(ConfigStore().load_settings().local_llm_model)
    installed = []
    for key, spec in MODEL_CATALOG.items():
        if is_model_ready("", key):
            installed.append((key, spec, resolve_model_path("", key), get_model_size_mb("", key) / 1024.0))

    if rt_ok and installed:
        print("[OK] AI engine & local model(s) ready:")
        print(f"     Engine: {get_llama_server_path()}")
        for key, spec, path, size_gb in installed:
            tag = " [active]" if key == active_key else ""
            print(f"     Model : {spec.display_name} ({size_gb:.2f} GB){tag} -> {path}")
        return 0
    if installed and not rt_ok:
        print("[INFO] Model file is present, but the official llama.cpp engine (~25 MB) is missing.")
        return 1
    default_spec = MODEL_CATALOG["gemma-4-e2b"]
    print(f"[INFO] Local AI model not downloaded yet (default: {default_spec.display_name}, optional: Qwen3.5-4B)")
    print(f"       Target folder: {resolve_model_path('', default_spec.key).parent}")
    return 1


def cmd_download_all_models() -> int:
    """Download every catalog model; the default model (first entry) becomes the active one."""
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from renamepaper.local_llm import DEFAULT_MODEL_KEY, MODEL_CATALOG

    keys = [DEFAULT_MODEL_KEY, *(k for k in MODEL_CATALOG if k != DEFAULT_MODEL_KEY)]
    result = 0
    active_set = False
    for key in keys:
        # If the default model fails, the next successful one is activated instead
        code = cmd_download_model(key, activate=not active_set)
        if code == EXIT_CANCELLED:
            return code
        if code == 0:
            active_set = True
        else:
            result = code
    return result


def cmd_download_model(model_arg: str = "gemma-4-e2b", *, activate: bool = True) -> int:
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from renamepaper.config import ConfigStore
    from renamepaper.local_llm import (
        download_llama_runtime,
        download_model,
        get_model_spec,
        is_runtime_current,
        resolve_model_path,
    )

    model_key = _resolve_cli_model_key(model_arg)
    spec = get_model_spec(model_key)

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
        if not is_runtime_current():
            print("1/2 Downloading official llama.cpp AI engine (~25 MB)...")
            exe = download_llama_runtime(progress_callback=_make_progress("Engine"))
            print(f"\n[OK] AI engine ready: {exe}")

        dest = resolve_model_path("", spec.key)
        print(f"2/2 Checking/downloading {spec.display_name} ({spec.size_hint_en}) -> {dest}")
        download_model(target_path=dest, progress_callback=_make_progress("Model "), model_key=spec.key)
        print("")
        if not activate:
            print(f"[OK] {spec.display_name} is ready (select it anytime in Settings).")
            return 0
        try:
            store = ConfigStore()
            settings = store.load_settings()
            settings.local_llm_enabled = True
            settings.local_llm_model = spec.key
            settings.local_llm_model_path = ""
            store.save_settings(settings)
        except OSError:
            pass
        print(f"[OK] AI engine and {spec.display_name} are ready and set as active model.")
        return 0
    except KeyboardInterrupt:
        print("\n[INFO] Download cancelled (progress saved in .part and can be resumed later).")
        return EXIT_CANCELLED
    except Exception as exc:
        print(f"\n[ERROR] Download failed: {exc}")
        return 1


def cmd_update_engine() -> int:
    """Replace an outdated or broken AI engine by the version this release was tested with."""
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from renamepaper.local_llm import MODEL_CATALOG, download_llama_runtime, is_model_ready, is_runtime_current

    if is_runtime_current() or not any(is_model_ready("", key) for key in MODEL_CATALOG):
        return 0
    print("Updating the AI engine (llama.cpp, ~25 MB)...")
    try:
        download_llama_runtime()
    except Exception as exc:
        print(f"[WARNING] AI engine not updated: {exc}")
        return 1
    if not is_runtime_current():
        print("[WARNING] AI engine not updated (possibly offline). The existing one stays in use.")
        return 1
    print("[OK] AI engine updated.")
    return 0


def _git(*args: str) -> str | None:
    """Output of a git command in the repository, None on failure."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        res = subprocess.run(
            ["git", "-C", str(REPO_ROOT), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def cmd_check_app_version() -> int:
    """Tell whether the source folder is behind its git branch. Exit code 10 = new version available."""
    print("Checking for a new ReNamePaper version...")
    top = _git("rev-parse", "--show-toplevel")
    if top is None or Path(top).resolve() != REPO_ROOT:
        print("[INFO] This folder is not a git checkout, so new versions cannot be detected.")
        print(f"       Get the latest version from {REPO_URL} and run the installer there.")
        return 0
    if _git("rev-parse", "@{upstream}") is None:
        print("[INFO] The current git branch has no remote counterpart, so new versions cannot be detected.")
        return 0
    if _git("fetch", "--quiet") is None:
        print("[WARNING] Could not check for a new version (possibly offline).")
        return 2
    behind = _git("rev-list", "--count", "HEAD..@{upstream}") or "0"
    if behind == "0":
        print("[OK] ReNamePaper itself is up to date.")
        return 0
    print(f"[INFO] A newer ReNamePaper version is available ({behind} change(s)).")
    print('       To get it, run "git pull" in this folder and then start this installer again.')
    return 10


def cmd_probe_python() -> int:
    v = sys.version_info
    if (3, 11) <= (v.major, v.minor) <= (3, 14):
        score = v.major * 10000 + v.minor * 100 + v.micro
        print(f"{score};{v.major}.{v.minor}.{v.micro};{sys.executable}")
        return 0
    return 1


def cmd_render_macos_icon(iconset_dir: str) -> int:
    """Render app_icon.svg into a macOS .iconset directory (16..1024 px PNGs for iconutil)."""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    svg_path = REPO_ROOT / "src" / "renamepaper" / "gui" / "app_icon.svg"
    if not svg_path.is_file():
        return 1

    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    app = QGuiApplication.instance() or QGuiApplication([])
    assert app is not None
    renderer = QSvgRenderer(str(svg_path))
    if not renderer.isValid():
        return 1

    out = Path(iconset_dir)
    out.mkdir(parents=True, exist_ok=True)
    specs = (
        ("icon_16x16.png", 16),
        ("icon_16x16@2x.png", 32),
        ("icon_32x32.png", 32),
        ("icon_32x32@2x.png", 64),
        ("icon_128x128.png", 128),
        ("icon_128x128@2x.png", 256),
        ("icon_256x256.png", 256),
        ("icon_256x256@2x.png", 512),
        ("icon_512x512.png", 512),
        ("icon_512x512@2x.png", 1024),
    )
    for fname, px in specs:
        img = QImage(px, px, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        renderer.render(painter, QRectF(0.0, 0.0, float(px), float(px)))
        painter.end()
        if not img.save(str(out / fname), "PNG"):
            return 1
    return 0


def cmd_is_newer(target_ver: str) -> int:
    try:
        target = tuple(int(x) for x in target_ver.strip().split(".")[:3])
    except ValueError:
        return 1
    # A new patch release (3.13.1 -> 3.13.2) is no reason to rebuild the environment
    return 0 if target[:2] > sys.version_info[:2] else 1


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(
            "Usage: installer_helper.py [probe-python|is-newer|check-app-version|check-updates|apply-updates|"
            "update-engine|"
            "model-status|download-model [gemma-4-e2b|qwen3.5-4b|both]|render-macos-icon <iconset_dir>]"
        )
        return 1
    cmd = argv[1].lower()
    if cmd == "probe-python":
        return cmd_probe_python()
    if cmd == "is-newer" and len(argv) >= 3:
        return cmd_is_newer(argv[2])
    if cmd == "check-app-version":
        return cmd_check_app_version()
    if cmd == "update-engine":
        return cmd_update_engine()
    if cmd == "check-updates":
        return cmd_check_updates()
    if cmd == "apply-updates":
        return cmd_apply_updates()
    if cmd == "model-status":
        return cmd_model_status()
    if cmd == "download-model" and len(argv) >= 3 and argv[2].lower() == "both":
        return cmd_download_all_models()
    if cmd == "download-model":
        return cmd_download_model(argv[2] if len(argv) >= 3 else "gemma-4-e2b")
    if cmd == "render-macos-icon" and len(argv) >= 3:
        return cmd_render_macos_icon(argv[2])
    print(f"Unknown command: {cmd}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
