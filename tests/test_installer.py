"""scripts/installer.py: „Öffnen mit“, KI-Modell und was beim Deinstallieren gelöscht wird."""

from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

import pytest
import requests

import installer
from renamepaper import config, local_llm
from renamepaper.local_llm import MODEL_CATALOG

ROOT = Path(__file__).resolve().parents[1]
GEMMA, QWEN = MODEL_CATALOG.values()
LINUX = sys.platform.startswith("linux")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Eigener Benutzerordner. Die Registry von Windows bekommt einen eigenen Zweig."""
    folder = tmp_path / "home"
    folder.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(folder))
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "LAUNCHER_YES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(installer._Windows, "classes", r"Software\ReNamePaper-Test")
    monkeypatch.setattr(local_llm, "is_runtime_current", lambda: True)
    monkeypatch.setattr(local_llm, "get_runtime_asset", lambda: "vorhanden")
    yield folder
    if sys.platform == "win32":
        subprocess.run(["reg", "delete", r"HKCU\Software\ReNamePaper-Test", "/f"], capture_output=True)


@pytest.fixture
def answer(home, monkeypatch):
    """Führt einen Befehl mit diesen Antworten aus ("" ist Enter). Danach endet die Eingabe."""

    def run(command: str, *answers: str) -> tuple[int, list[str]]:
        asked: list[str] = []
        waiting = list(answers)

        def respond(prompt: str = "") -> str:
            asked.append(prompt.strip())
            if not waiting:
                raise EOFError
            return waiting.pop(0)

        monkeypatch.setattr("builtins.input", respond)
        monkeypatch.setattr("sys.argv", ["installer.py", command])
        code = installer.main()
        assert not waiting, f"nicht gefragt nach: {waiting}"
        return code, asked

    return run


@pytest.fixture
def downloads(monkeypatch):
    """Statt zu laden: die geladenen Modelle; ein Eintrag in `errors` lässt eines scheitern."""
    loaded: list[str] = []
    errors: dict[str, BaseException] = {}

    def download(*, model_key: str, progress_callback) -> None:
        progress_callback(0, 10)
        if model_key in errors:
            raise errors[model_key]
        progress_callback(10, 10)
        loaded.append(model_key)

    monkeypatch.setattr(local_llm, "download_model", download)
    monkeypatch.setattr(local_llm, "is_model_ready", lambda path="", key="": key in loaded or path in loaded)
    loaded_and_errors = type("Downloads", (), {"loaded": loaded, "errors": errors})
    return loaded_and_errors


def _settings():
    return config.ConfigStore().load_settings()


# ── KI-Modell ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("", []), ("n", []), ("1", [GEMMA]), ("2", [QWEN]), ("3", [GEMMA, QWEN])],
)
def test_a_model_is_only_downloaded_if_it_was_chosen(answer, downloads, typed, expected):
    assert answer("setup", "", typed)[0] == 0
    assert downloads.loaded == [spec.key for spec in expected]
    if expected:  # bei beiden ist das empfohlene aktiv
        assert _settings().local_llm_model == expected[0].key and _settings().local_llm_enabled


def test_other_answers_are_asked_again(answer, downloads):
    code, asked = answer("setup", "vielleicht", "y", "y", "4", "2")
    assert code == 0 and len(asked) == 5 and downloads.loaded == [QWEN.key]


def test_unattended_and_without_input_no_model_is_downloaded(answer, downloads, monkeypatch):
    assert answer("setup", "") == (1, [installer._open_with().question + " [Y/n]", _model_question()])
    assert answer("setup")[0] == 1
    monkeypatch.setenv("LAUNCHER_YES", "1")
    assert answer("setup") == (0, [])
    assert downloads.loaded == []


def _model_question() -> str:
    return "Download one now? Enter 1, 2 or 3, or only Enter for none:"


def test_the_question_names_every_model_with_its_source(answer, downloads, capsys):
    answer("setup", "", "")
    said = capsys.readouterr().out
    for number, spec in enumerate(MODEL_CATALOG.values(), 1):
        assert f"{number}  {spec.short_name}: {spec.size_hint_en}" in said and spec.repo_url in said
    assert f"~{(GEMMA.download_size + QWEN.download_size) / 1e9:.1f} GB" in said


def test_if_one_model_fails_the_other_is_used(answer, downloads, capsys):
    downloads.errors[GEMMA.key] = requests.ConnectionError("Name or service not known")
    assert answer("setup", "", "3")[0] == 1
    assert downloads.loaded == [QWEN.key] and _settings().local_llm_model == QWEN.key
    said = capsys.readouterr().out
    assert "[!] Gemma 4 E2B: No connection to the server." in said and "continues where" in said


def test_ctrl_c_stops_all_downloads_but_keeps_what_is_there(answer, downloads, capsys):
    downloads.errors[GEMMA.key] = KeyboardInterrupt()
    assert answer("setup", "", "3")[0] == 1 and downloads.loaded == []
    assert "The next attempt continues here." in capsys.readouterr().out
    del downloads.errors[GEMMA.key]
    downloads.errors[QWEN.key] = KeyboardInterrupt()
    assert answer("setup", "", "3")[0] == 1 and _settings().local_llm_model == GEMMA.key


def _use(**changes: object) -> None:
    store = config.ConfigStore()
    settings = store.load_settings()
    for name, value in changes.items():
        setattr(settings, name, value)
    store.save_settings(settings)


@pytest.mark.parametrize("own_file", ["", "/mein/modell.gguf"])
def test_with_a_model_only_llama_cpp_is_offered(answer, downloads, monkeypatch, own_file):
    downloads.loaded.append(own_file or QWEN.key)
    _use(local_llm_model=QWEN.key, local_llm_model_path=own_file, local_llm_enabled=False)
    before = _settings()
    assert answer("setup", "")[0] == 0  # keine weitere Frage

    engine: list[bool] = []
    monkeypatch.setattr(local_llm, "is_runtime_current", lambda: bool(engine))
    monkeypatch.setattr(local_llm, "download_llama_runtime", lambda **_kw: engine.append(True))
    assert answer("setup", "", "n")[0] == 0 and not engine
    code, asked = answer("setup", "", "y")
    assert code == 0 and engine and "25 MB" in asked[1] and _settings() == before


def test_a_model_of_healthpy_can_be_used(answer, downloads):
    downloads.loaded.append(QWEN.key)
    code, asked = answer("setup", "", "n")
    assert code == 0 and "Use it from now on?" in asked[1] and _settings().local_llm_model == GEMMA.key
    assert answer("setup", "", "")[0] == 0 and _settings().local_llm_model == QWEN.key


def test_an_outdated_llama_cpp_stays_if_the_new_one_cannot_be_loaded(answer, downloads, monkeypatch, capsys):
    downloads.loaded.append(GEMMA.key)
    monkeypatch.setattr(local_llm, "is_runtime_current", lambda: False)
    monkeypatch.setattr(local_llm, "download_llama_runtime", lambda **_kw: None)
    assert answer("setup", "", "")[0] == 0 and "stays in use" in capsys.readouterr().out


def test_a_computer_without_llama_cpp_is_not_asked(answer, downloads, monkeypatch):
    monkeypatch.setattr(local_llm, "get_runtime_asset", lambda: None)
    assert len(answer("setup", "")[1]) == 1


# ── Deinstallieren ───────────────────────────────────────────────────────────


@pytest.fixture
def files(home):
    """Alles, was ReNamePaper anlegt, dazu Dateien des Nutzers in denselben Ordnern."""
    data, shared = config.get_config_dir(), config.get_shared_models_dir()
    own = [
        *(data / name for name in ("settings.json", "settings.json.bak", "settings.json.bak2", "custom_journals.json")),
        *(data / name for name in ("pending_renames.json", "doi_cache.json", ".settings.json.1a2b3c4d.tmp", "instance.lock")),
        *(data / "logs" / name for name in ("renamepaper.log", "renamepaper.log.1")),
        *(data / "models" / name for name in (GEMMA.filename, f"{QWEN.filename}.part", "Qwen3.5-2B-Q4_K_M.gguf")),
        data / "runtime" / "llama-b1" / "llama-server",
    ]
    models = [shared / GEMMA.filename, shared / QWEN.filename, shared / f"{QWEN.filename}.part"]
    foreign = [data / "notizen.txt", data / "models" / "eigenes.gguf", shared / "anderes.gguf"]
    for path in (*own, *models, *foreign):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    return type("Files", (), {"data": data, "shared": shared, "own": own, "models": models, "foreign": foreign})


def _existing(paths: list[Path]) -> list[Path]:
    return [path for path in paths if path.exists()]


def test_uninstalling_keeps_everything_unless_told_otherwise(files, answer, monkeypatch):
    assert answer("uninstall", "", "")[0] == 0
    monkeypatch.setenv("LAUNCHER_YES", "1")
    assert answer("uninstall") == (0, [])
    everything = files.own + files.models + files.foreign
    assert _existing(everything) == everything


def test_only_what_belongs_to_renamepaper_is_deleted(files, answer, capsys):
    assert answer("uninstall", "y", "n")[0] == 0
    listed = capsys.readouterr().out.split("earlier versions are there as well: ")[1].splitlines()[0]
    # Die Reihenfolge hängt vom System ab: Windows sortiert Pfade ohne Rücksicht auf Groß- und Kleinschreibung
    assert sorted(listed.split(", ")) == sorted([GEMMA.filename, f"{QWEN.filename}.part", "Qwen3.5-2B-Q4_K_M.gguf"])
    assert _existing(files.own) == [] and _existing(files.models) == files.models
    assert answer("uninstall", "y")[0] == 0
    assert _existing(files.models) == [] and _existing(files.foreign) == files.foreign
    for path in files.foreign:
        path.unlink()
    assert answer("uninstall") == (0, [])  # nichts mehr zu fragen
    assert not files.data.exists() and not files.shared.exists()


def test_nothing_is_deleted_before_the_last_answer(files, answer):
    assert answer("uninstall", "y")[0] == 1
    assert _existing(files.own) == files.own and _existing(files.models) == files.models


@pytest.mark.parametrize("delete", ["y", ""])
def test_a_model_that_healthpy_uses_has_a_question_of_its_own(files, answer, delete):
    healthpy = files.shared / local_llm.HEALTHPY_VISION_FILENAME
    healthpy.write_text("x")
    assert answer("uninstall", "n", "n")[0] == 0  # wer die Modelle behält, wird danach nicht gefragt
    code, asked = answer("uninstall", "n", "y", delete)
    assert code == 0 and asked[2] == "Delete it anyway? [y/N]"
    assert healthpy.exists() and files.models[1].exists() == (delete == "")
    assert not files.models[0].exists() and not files.models[2].exists()


def test_a_model_in_the_old_folder_stays_for_healthpy(files, answer):
    (files.shared / local_llm.HEALTHPY_VISION_FILENAME).write_text("x")
    files.models[1].unlink()
    (files.data / "models" / QWEN.filename).write_text("von Healthpy benutzt")
    assert answer("uninstall", "y", "n")[0] == 0
    assert files.models[1].read_text() == "von Healthpy benutzt"


@pytest.mark.skipif(os.name == "nt", reason="Verknüpfungen brauchen unter Windows besondere Rechte")
def test_only_the_link_is_deleted(files, answer, tmp_path):
    disk = tmp_path / "platte"
    (files.data / "runtime").rename(disk)
    (files.data / "runtime").symlink_to(disk)
    assert answer("uninstall", "y", "n")[0] == 0
    assert (disk / "llama-b1" / "llama-server").exists() and not (files.data / "runtime").is_symlink()


def test_an_error_is_told_without_a_traceback(files, answer, monkeypatch, capsys):
    monkeypatch.setattr(installer, "_delete", lambda _p: (_ for _ in ()).throw(PermissionError(13, "in use")))
    assert answer("uninstall", "y", "")[0] == 1 and "[!] File access failed (in use)." in capsys.readouterr().out


# ── „Öffnen mit“ ─────────────────────────────────────────────────────────────


def _place(home: Path) -> Path:
    if sys.platform == "darwin":
        return home / "Applications/ReNamePaper.app/Contents/MacOS/ReNamePaper"
    return home / ".local/share/applications/renamepaper.desktop"


@pytest.mark.skipif(sys.platform == "win32", reason="dort in der Registry")
def test_open_with_can_be_added_and_removed(home, answer, downloads):
    place = _place(home)
    answer("setup", "", "")
    assert installer._points_here(place.read_text(encoding="utf-8"))
    answer("setup", "n", "")
    assert not place.exists()
    answer("setup", "", "")
    answer("uninstall", *([""] if _settings_exist() else []))
    assert not place.exists()


def _settings_exist() -> bool:
    return bool(installer._own_data(config.get_config_dir()))


@pytest.mark.skipif(sys.platform == "win32", reason="dort in der Registry")
@pytest.mark.parametrize("folder", ["/another/copy", f"{ROOT}-main", f"{ROOT}2"])
def test_another_copy_of_the_program_is_left_alone(home, answer, folder):
    place = _place(home)
    place.parent.mkdir(parents=True)
    place.write_text(f'Exec="{folder}/start.sh" %F')
    assert answer("uninstall")[0] == 0 and place.exists()


@pytest.mark.skipif(not LINUX, reason="Linux")
@pytest.mark.parametrize("desktop", ["Schreibtisch", "Mein Büro", "Desktop"])
def test_the_links_of_the_old_installer_are_replaced(home, answer, downloads, desktop):
    if desktop != "Desktop":
        if not shutil.which("xdg-user-dir"):
            pytest.skip("xdg-user-dir nicht installiert")
        (home / ".config").mkdir()
        (home / ".config/user-dirs.dirs").write_text(f'XDG_DESKTOP_DIR="$HOME/{desktop}"\n', encoding="utf-8")
    old = f'[Desktop Entry]\nName=ReNamePaper\nExec="{ROOT}/start.sh" %F\nMimeType=application/pdf;\n'
    menu, shortcut = _place(home), home / desktop / "renamepaper.desktop"
    for path in (menu, shortcut):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(old, encoding="utf-8")
    assert answer("setup", "", "")[0] == 0
    assert not shortcut.exists()
    lines = menu.read_text(encoding="utf-8").splitlines()
    assert f'Exec="{ROOT}/run.sh" --start %F' in lines and "MimeType=application/pdf;" in lines
    assert "NoDisplay=true" in lines  # im Menü steht schon der Eintrag des Launchers


@pytest.mark.skipif(not LINUX, reason="Linux")
@pytest.mark.parametrize("name", ["Größe (1)", "it's", "a $x `y` \"z\"", "b\\c", "wow!"])
def test_the_program_may_be_in_any_folder(home, tmp_path, monkeypatch, name):
    folder = tmp_path / name
    folder.mkdir()
    (folder / "run.sh").write_text('#!/bin/sh\nprintf "%s|" "$@" > "$(dirname "$0")/args"\n')
    (folder / "run.sh").chmod(0o755)
    monkeypatch.setattr(installer, "ROOT", folder)
    installer._Linux().add()
    entry = _place(home)
    assert installer._points_here(entry.read_text(encoding="utf-8"))
    if shutil.which("gio"):  # öffnet Dateien so wie ein Dateimanager
        subprocess.run(["gio", "launch", str(entry), "/tmp/Müller & Söhne.pdf", "/tmp/b.pdf"], check=True, timeout=20)
        subprocess.run(["sh", "-c", 'until [ -s "$1" ]; do sleep 0.05; done', "-", str(folder / "args")], timeout=20)
        assert (folder / "args").read_text() == "--start|/tmp/Müller & Söhne.pdf|/tmp/b.pdf|"
    installer._Linux().remove()
    assert not entry.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="macOS, soweit es auch unter Linux geht")
def test_the_app_for_macos(home, tmp_path, monkeypatch):
    if not shutil.which("iconutil"):
        (tmp_path / "iconutil").write_text('#!/bin/sh\nls "$3" > "$5"\n')
        (tmp_path / "iconutil").chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    folder = tmp_path / "it's (1)"
    python = folder / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\necho "$$ $*" > "{tmp_path}/args"\n')
    python.chmod(0o755)
    monkeypatch.setattr(installer, "ROOT", folder)
    monkeypatch.setattr(installer, "START", folder / "src/start.py")
    app = home / "Applications/ReNamePaper.app"
    installer._MacOS().add()

    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert info["CFBundleDocumentTypes"][0]["LSItemContentTypes"] == ["com.adobe.pdf"]
    assert (app / "Contents/Resources" / f"{info['CFBundleIconFile']}.icns").stat().st_size > 100
    # macOS übergibt geöffnete PDFs nur an genau den Prozess, den es gestartet hat
    started = subprocess.Popen([app / "Contents/MacOS" / info["CFBundleExecutable"], "a b.pdf"])
    assert started.wait(20) == 0
    assert (tmp_path / "args").read_text().split(" ", 1) == [str(started.pid), f"{folder}/src/start.py a b.pdf\n"]

    installer._MacOS().remove()
    assert not app.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Registry")
def test_open_with_on_windows(home, answer, downloads):
    import winreg

    def command() -> str:
        return winreg.QueryValue(winreg.HKEY_CURRENT_USER, r"Software\ReNamePaper-Test\ReNamePaper.pdf\shell\open\command")

    answer("setup", "", "")
    assert command() == f'"{ROOT}\\.venv\\Scripts\\pythonw.exe" "{ROOT}\\src\\start.py" "%1"'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\ReNamePaper-Test\.pdf\OpenWithProgids") as key:
        assert winreg.EnumValue(key, 0)[0] == "ReNamePaper.pdf"
    answer("setup", "n", "")
    with pytest.raises(OSError):
        command()


# ── Dateien des Launchers und Selbsttest ─────────────────────────────────────


def test_launcher_files_have_the_right_line_ends():
    sh, bat = (ROOT / "run.sh").read_bytes(), (ROOT / "run.bat").read_bytes()
    assert sh.startswith(b"#!/usr/bin/env bash\n") and b"\r" not in sh
    assert b",,}" not in sh and b"^^}" not in sh, "macOS hat nur bash 3.2"
    assert b"\r\n" in bat and b"\n" not in bat.replace(b"\r\n", b"")
    if os.name != "nt":
        assert os.access(ROOT / "run.sh", os.X_OK), "run.sh braucht das Ausführrecht (git update-index --chmod=+x)"


@pytest.mark.parametrize("broken", [False, True])
def test_the_check_notices_a_broken_package(home, tmp_path, broken):
    (tmp_path / "module").mkdir()
    if broken:
        (tmp_path / "module" / "requests.py").write_text("class Session: pass\n")
    env = {**os.environ, "PYTHONPATH": str(tmp_path / "module")}
    done = subprocess.run([sys.executable, str(ROOT / "scripts/check.py")], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == broken, done.stdout + done.stderr
    assert ("[!] ask_a_server" in done.stdout) == broken
    assert list(home.iterdir()) == []  # nichts beim Nutzer angelegt
