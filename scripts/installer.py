"""ReNamePaper's own part of installing: "Open with", the AI model, and what is deleted when uninstalling.

Called by scripts/launcher.py, see [tool.launcher] in pyproject.toml:

    python scripts/installer.py setup
    python scripts/installer.py uninstall

With --yes (LAUNCHER_YES=1) every question gets its default answer: no model is downloaded, and neither settings nor
models are deleted. The end of the input ends the command, and what was not answered by then is not done.
"""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import math
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from renamepaper import __version__, config, local_llm
from renamepaper.errors import UserError, user_message
from renamepaper.local_llm import MODEL_CATALOG, ModelSpec

START = ROOT / "src" / "start.py"
GUI = ROOT / "src" / "renamepaper" / "gui"


# ── Asking ───────────────────────────────────────────────────────────────────


def _unattended() -> bool:
    return bool(os.environ.get("LAUNCHER_YES"))


def _say(text: str = "") -> None:
    print(f"  {text}" if text else "", flush=True)


def _confirm(question: str, default: bool) -> bool:
    prompt = f"  {question} {'[Y/n]' if default else '[y/N]'} "
    if _unattended():
        print(f"{prompt}{'y' if default else 'n'} (--yes)", flush=True)
        return default
    while True:
        answer = input(prompt).strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes", "j", "ja"):
            return True
        if answer in ("n", "no", "nein"):
            return False
        _say("Please answer y or n.")


# ── "Open with" for PDF files ────────────────────────────────────────────────


def _points_here(content: str) -> bool:
    """Not so if it starts a copy of the program in another folder."""
    folder = f"{ROOT}{os.sep}"
    return any(form in content for form in (folder, _exec_quote(folder)[1:-1], folder.replace("'", "'\"'\"'")))


def _exec_quote(text: str) -> str:
    """Quote for Exec= in a .desktop file: once for the argument, once for the value of the key."""
    for char in '\\"$`':
        text = text.replace(char, "\\" + char)
    return '"' + text.replace("%", "%%").replace("\\", "\\\\") + '"'


class _Linux:
    """A second menu entry that is not shown in the menu. The visible one of the launcher cannot take files.

    It has the name of the only entry until December 2026, so it replaces that, and a chosen default program stays.
    """

    question = 'Offer ReNamePaper under "Open with" for PDF files?'

    @staticmethod
    def _entry() -> Path:
        data = os.environ.get("XDG_DATA_HOME", "").strip() or Path.home() / ".local" / "share"
        return Path(data) / "applications" / "renamepaper.desktop"

    def _tell_the_desktop(self) -> None:
        if shutil.which("update-desktop-database"):
            subprocess.run(["update-desktop-database", str(self._entry().parent)], capture_output=True)

    def add(self) -> None:
        icon = str(GUI / "app_icon.svg").replace("\\", "\\\\")
        self._entry().parent.mkdir(parents=True, exist_ok=True)
        self._entry().write_text(
            "[Desktop Entry]\nType=Application\nName=ReNamePaper\n"
            "Comment=Automatically rename scientific PDF papers and books\n"
            f"Exec={_exec_quote(str(ROOT / 'run.sh'))} --start %F\n"
            f"Icon={icon}\nMimeType=application/pdf;\nNoDisplay=true\n",
            encoding="utf-8",
        )
        self._tell_the_desktop()

    def remove(self) -> None:
        self._delete(self._entry())
        self._tell_the_desktop()

    @staticmethod
    def _delete(entry: Path) -> None:
        if entry.is_file() and _points_here(entry.read_text(encoding="utf-8", errors="replace")):
            entry.unlink()

    def remove_old_shortcut(self) -> None:
        """On the desktop, until December 2026. The launcher calls its own ReNamePaper.desktop."""
        found = ""
        if shutil.which("xdg-user-dir"):
            found = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True).stdout.strip()
        for desktop in {Path(found or Path.home()), Path.home() / "Desktop"}:
            self._delete(desktop / "renamepaper.desktop")


class _MacOS:
    """A small app, because Finder and the Dock can open files only with an app."""

    question = 'Create ReNamePaper.app in ~/Applications, for Spotlight, the Dock and "Open With"?'

    @staticmethod
    def _contents() -> Path:
        return Path.home() / "Applications" / "ReNamePaper.app" / "Contents"

    def _program(self) -> Path:
        return self._contents() / "MacOS" / "ReNamePaper"

    def add(self) -> None:
        self._program().parent.mkdir(parents=True, exist_ok=True)
        # Not with run.sh: macOS gives the opened files only to the process it has started itself. "exec" stays that
        # process, but uv starts Python as another one.
        python = ROOT / ".venv" / "bin" / "python"
        self._program().write_text(
            f'#!/bin/bash\nexec {shlex.quote(str(python))} {shlex.quote(str(START))} "$@"\n', encoding="utf-8"
        )
        self._program().chmod(0o755)
        info = {
            "CFBundleName": "ReNamePaper",
            "CFBundleDisplayName": "ReNamePaper",
            "CFBundleIdentifier": "io.github.yahyashubbak.renamepaper",
            "CFBundleVersion": __version__,
            "CFBundleShortVersionString": __version__,
            "CFBundlePackageType": "APPL",
            "CFBundleExecutable": "ReNamePaper",
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
            "CFBundleDocumentTypes": [{
                "CFBundleTypeName": "PDF Document",
                "CFBundleTypeRole": "Editor",
                "LSHandlerRank": "Alternate",
                "LSItemContentTypes": ["com.adobe.pdf"],
            }],
        }
        icon = self._contents() / "Resources" / "ReNamePaper.icns"
        icon.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(suffix=".iconset") as folder:
            render_iconset(Path(folder))
            if subprocess.run(["iconutil", "-c", "icns", folder, "-o", str(icon)]).returncode == 0:
                info["CFBundleIconFile"] = icon.stem
        (self._contents() / "Info.plist").write_bytes(plistlib.dumps(info))

    def remove(self) -> None:
        if self._program().is_file() and _points_here(self._program().read_text(encoding="utf-8", errors="replace")):
            shutil.rmtree(self._contents().parent)

    def remove_old_shortcut(self) -> None:
        pass


def render_iconset(folder: Path) -> None:
    """The pictures that iconutil turns into an icon for macOS."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    _app = QGuiApplication.instance() or QGuiApplication([])  # has to stay while drawing
    renderer = QSvgRenderer(str(GUI / "app_icon.svg"))
    for size in (16, 32, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            image = QImage(size * scale, size * scale, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            renderer.render(painter)
            painter.end()
            image.save(str(folder / f"icon_{size}x{size}{suffix}.png"))


class _Windows:
    """Entries in the user's part of the registry."""

    question = _Linux.question
    classes = r"Software\Classes"
    name = "ReNamePaper.pdf"

    def _tell_the_desktop(self) -> None:
        import ctypes

        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED

    def add(self) -> None:
        import winreg

        # Not with run.bat: Windows starts the program once for each selected file, and each would open a console.
        python = ROOT / ".venv" / "Scripts" / "pythonw.exe"
        for key, name, value in (
            (rf"{self.name}\Application", "ApplicationName", "ReNamePaper"),
            (rf"{self.name}\Application", "ApplicationIcon", f"{GUI / 'app_icon.ico'},0"),
            (rf"{self.name}\shell\open\command", "", f'"{python}" "{START}" "%1"'),
            (r".pdf\OpenWithProgids", self.name, ""),
        ):
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{self.classes}\{key}") as opened:
                winreg.SetValueEx(opened, name, 0, winreg.REG_SZ, value)
        self._tell_the_desktop()

    def remove(self) -> None:
        import winreg

        own = rf"{self.classes}\{self.name}"
        try:
            command = winreg.QueryValue(winreg.HKEY_CURRENT_USER, rf"{own}\shell\open\command")
        except OSError:
            return
        if not _points_here(command):
            return
        for key in (r"\shell\open\command", r"\shell\open", r"\shell", r"\Application", ""):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, own + key)
        with (
            contextlib.suppress(OSError),  # not there
            winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{self.classes}\.pdf\OpenWithProgids") as opened,
        ):
            winreg.DeleteValue(opened, self.name)
        self._tell_the_desktop()

    def remove_old_shortcut(self) -> None:
        """The launcher replaces it, because it has the same name."""


def _open_with() -> _Linux | _MacOS | _Windows:
    return {"win32": _Windows, "darwin": _MacOS}.get(sys.platform, _Linux)()


# ── The AI model ─────────────────────────────────────────────────────────────

_REMARKS = {"gemma-4-e2b": "fast, recommended", "qwen3.5-4b": "slower, slightly better titles"}


def _offer_model() -> None:
    if local_llm.get_runtime_asset() is None:  # there is no llama.cpp for this computer
        return
    settings = config.ConfigStore().load_settings()
    _say()
    if local_llm.is_model_ready(settings.local_llm_model_path, settings.local_llm_model):
        name = local_llm.infer_model_short_name(settings.local_llm_model_path, settings.local_llm_model)
        _say(f"[OK] AI model: {name}")
        question = "llama.cpp, which runs it, is missing or outdated. Download it now (about 25 MB)?"
        if not local_llm.is_runtime_current() and _confirm(question, settings.local_llm_enabled):
            _download_engine()
        return
    if found := [spec for key, spec in MODEL_CATALOG.items() if local_llm.is_model_ready("", key)]:
        _say(f"The AI model {found[0].short_name} is already on this computer, but ReNamePaper does not use it.")
        if _confirm("Use it from now on? If llama.cpp is missing, it is downloaded (about 25 MB).", settings.local_llm_enabled):
            _download(found[:1])
        return

    _say("Optional: an AI model shortens long titles and helps with unclear PDFs. It runs only on this computer.")
    _say("Without it, ReNamePaper uses built-in rules. You can also download it later in the settings of ReNamePaper.")
    models = list(MODEL_CATALOG.values())
    for number, spec in enumerate(models, 1):
        memory = math.ceil(spec.min_free_ram_mb / 1024)
        _say(f"  {number}  {spec.short_name}: {spec.size_hint_en}, needs {memory} GB of free memory, {_REMARKS[spec.key]}")
        _say(f"     {spec.repo_url}")
    total = sum(spec.download_size for spec in models) / 1e9
    _say(f"  3  both: ~{total:.1f} GB. {models[0].short_name} is used until you change it in the settings.")
    if chosen := _ask_for_models(models):
        _download(chosen)


def _ask_for_models(models: list[ModelSpec]) -> list[ModelSpec]:
    prompt = "  Download one now? Enter 1, 2 or 3, or only Enter for none: "
    if _unattended():
        print(f"{prompt}none (--yes)", flush=True)
        return []
    choices = {"": [], "n": [], "no": [], "nein": [], "1": models[:1], "2": models[1:], "3": models}
    while (answer := input(prompt).strip().lower()) not in choices:
        pass
    return choices[answer]


def _with_progress(label: str, load: Callable[..., object], **options: str) -> None:
    from pacman_prog_bar import MultiPacmanProgress

    with MultiPacmanProgress(layout="download") as bars:
        bar = None

        def show(done: int, total: int) -> None:
            nonlocal bar
            if bar is None:
                bar = bars.add_bar(label, total or None)
            bars.update(bar, done)

        load(progress_callback=show, **options)


def _download_engine() -> None:
    if not local_llm.is_runtime_current():
        _with_progress("llama.cpp", local_llm.download_llama_runtime)
        if not local_llm.is_runtime_current():
            _say("[!] llama.cpp could not be updated. The version that is there stays in use.")


def _download(chosen: list[ModelSpec]) -> None:
    """Use the first model that arrives, even if the next one fails or is cancelled."""
    _download_engine()
    in_use = failed = False
    for spec in chosen:
        try:
            _with_progress(spec.short_name, local_llm.download_model, model_key=spec.key)
        except (OSError, UserError) as error:
            _say(f"[!] {spec.short_name}: {user_message(error, 'en')}")
            failed = True
            continue
        except KeyboardInterrupt:
            _say("Cancelled. The next attempt continues here.")
            raise
        if not in_use:
            store = config.ConfigStore()
            settings = store.load_settings()
            settings.local_llm_enabled, settings.local_llm_model, settings.local_llm_model_path = True, spec.key, ""
            store.save_settings(settings)
            in_use = True
        _say(f"[OK] {spec.short_name} is ready.")
    if failed:
        raise UserError(de="", en="Not everything was downloaded. The next attempt continues where this one stopped.")


# ── Commands ─────────────────────────────────────────────────────────────────


def setup() -> None:
    shutil.rmtree(ROOT / ".venv.old", ignore_errors=True)  # left behind if install.sh was interrupted (until 2026)
    open_with = _open_with()
    if _confirm(open_with.question, True):
        open_with.add()
    else:
        open_with.remove()
    open_with.remove_old_shortcut()
    _offer_model()


def _own_data(folder: Path) -> list[Path]:
    """What ReNamePaper has put into its data folder. Until version 0.12.1 this included the models."""
    names = ["instance.lock*", "logs/renamepaper.log*", "runtime"]
    for name in ("settings.json", "custom_journals.json", "pending_renames.json", "doi_cache.json"):
        names += [name, f"{name}.bak*", f".{name}.*.tmp"]
    for model in (*(spec.filename for spec in MODEL_CATALOG.values()), config._LEGACY_MODEL_FILENAME):
        names += [f"models/{model}", f"models/{model}.part"]
    return sorted(path for name in names for path in folder.glob(name))


def _delete(paths: list[Path]) -> None:
    for path in paths:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)


def _remove_if_empty(*folders: Path) -> None:
    for folder in folders:
        with contextlib.suppress(OSError):  # not empty, not there, a link, or a drive of its own
            folder.rmdir()


def uninstall() -> None:
    """All questions come first, so that Ctrl+C at one of them leaves everything as it is."""
    folder, shared = config.get_config_dir(), config.get_shared_models_dir()
    qwen = shared / MODEL_CATALOG["qwen3.5-4b"].filename
    data = _own_data(folder)
    models = [shared / f"{spec.filename}{end}" for spec in MODEL_CATALOG.values() for end in ("", ".part")]
    models = [path for path in models if path.exists()]
    healthpy = [qwen] if qwen in models and local_llm.is_used_by_healthpy(qwen) else []
    models = [path for path in models if path not in healthpy]

    delete_data = delete_models = delete_healthpy = False
    if data:
        _say(f"Your settings, journal abbreviations and the AI engine (llama.cpp) are in {folder}.")
        if earlier := [path.name for path in data if path.parent.name == "models"]:
            _say(f"AI models of earlier versions are there as well: {', '.join(earlier)}")
        delete_data = _confirm("Delete them as well?", False)
    if models:
        size = sum(path.stat().st_size for path in models) / 1e9
        _say(f"The AI models are in {shared} ({size:.1f} GB): {', '.join(path.name for path in models)}")
        delete_models = _confirm("Delete them as well? Other programs may use them too.", False)
    if healthpy and (delete_models or not models):
        _say(f"This AI model is also used by Healthpy, which would have to download it again: {qwen}")
        delete_healthpy = _confirm("Delete it anyway?", False)

    if delete_data:
        old_qwen = folder / "models" / qwen.name
        if old_qwen in data and local_llm.is_used_by_healthpy(old_qwen) and not qwen.exists():
            old_qwen.replace(qwen)  # Healthpy uses it there as well
        _delete(data)
    if delete_models:
        _delete(models)
    if delete_healthpy:
        _delete(healthpy)
    _remove_if_empty(folder / "logs", folder / "models", folder, shared)
    _open_with().remove()
    _open_with().remove_old_shortcut()
    if folder.exists():
        _say(f"[OK] What is in {folder} stays.")


def main() -> int:
    try:
        {"setup": setup, "uninstall": uninstall}[sys.argv[1]]()
    except (EOFError, KeyboardInterrupt):
        print()
        return 1
    except (OSError, UserError) as error:
        _say(f"[!] {user_message(error, 'en')}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
