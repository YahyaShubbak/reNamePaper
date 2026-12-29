# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Install, start, update and uninstall the program in this folder.

Called by run.sh and run.bat, which find uv first. This file is the same in
every project; what differs is in [tool.launcher] in pyproject.toml. It is
maintained in the "launcher" folder and copied from there by sync.py, so
change it there.

It runs on a Python of uv's own, never on .venv, because it has to be able to
replace .venv.
"""

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import traceback
from collections.abc import Iterator
from pathlib import Path
from typing import NoReturn

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"
MACOS = sys.platform == "darwin"
INTERACTIVE = sys.stdin.isatty() and sys.stdout.isatty()
# Whether the window closes at the end: always on Windows, elsewhere if a menu entry or a double click has opened it.
WINDOW_CLOSES = WINDOWS or "LAUNCHER_WINDOW" in os.environ
PATIENCE = 10  # seconds that a program gets to end after its window has been closed
assume_yes = False

HELP = """\
Usage: {starter} [command] [options for the program]

Without a command: installs {title} if necessary, otherwise shows a menu.

  --start      start without the menu; everything after it goes to {title}
  --install    install, or repair the installation
  --update     look for a new version and for newer packages
  --uninstall  remove the installation, but not your data
  --yes        do not ask, take the default answers (not after --start)
  --help       show this help

Other options go to {title}, for example: {starter} --start --help
"""

NODE = {
    "name": "Node.js", "why": "builds the web interface", "command": "npm", "required": True,
    "pacman": "nodejs npm", "apt": "nodejs npm", "dnf": "nodejs npm", "brew": "node", "winget": "OpenJS.NodeJS.LTS",
}


# ── Talking to the user ──────────────────────────────────────────────────────


def _color(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if sys.stdout.isatty() and not os.environ.get("NO_COLOR") else text


def banner() -> None:
    """The name in large orange letters. Not in a log, a narrow window or an old character set, which would garble it."""
    lines = CONFIG.get("banner", "").strip("\n").splitlines()
    if not lines or not sys.stdout.isatty() or shutil.get_terminal_size().columns < max(map(len, lines)) + 3:
        return
    try:
        "".join(lines).encode(sys.stdout.encoding)
    except UnicodeEncodeError:
        return
    print()
    for number, line in enumerate(lines):
        shade = (208, 202, 166)[number * 3 // len(lines)]  # from light to dark orange
        info(_color(f"38;5;{shade}", line))
    if version := project_version():  # below, at the right edge
        info(_color("38;5;166", f"v{version}".rjust(max(map(len, lines)))))


def project_version() -> str:
    """The number in pyproject.toml, or in the file that [tool.launcher] names. "" for a 0: nobody counts versions there."""
    version = _pyproject.get("project", {}).get("version", "")
    if "version" in CONFIG:
        with contextlib.suppress(OSError):
            found = re.search(r"""^\w*version\w*\s*=\s*["'](.+?)["']""", (PROJECT / CONFIG["version"]).read_text(encoding="utf-8"), re.M | re.I)
            version = found[1] if found else ""
    return version if version.strip("0.") else ""


def heading(text: str) -> None:
    print(f"\n{_color('1', text)}", flush=True)


def info(text: str) -> None:
    print(f"  {text}", flush=True)


def ok(text: str) -> None:
    info(f"{_color('32', '[OK]')} {text}")


def warn(text: str) -> None:
    info(f"{_color('33', '[!]')} {text}")


class Stop(Exception):
    """Ends the launcher with this message."""


def fail(text: str) -> NoReturn:
    raise Stop(text)


def confirm(question: str, default: bool = True) -> bool:
    """Ask a y/n question. Enter takes the capital letter, the end of input means no."""
    prompt = f"  {question} {'[Y/n]' if default else '[y/N]'} "
    if assume_yes:
        print(f"{prompt}{'y' if default else 'n'} (--yes)", flush=True)
        return default
    if not INTERACTIVE:
        print(f"{prompt}n (no terminal to answer in)", flush=True)
        return False
    while True:
        try:
            answer = input(prompt).strip().lower()
        except EOFError:
            print()
            return False
        if not answer:
            return default
        if answer in ("y", "yes", "j", "ja"):
            return True
        if answer in ("n", "no", "nein"):
            return False
        info("Please answer y or n.")


# ── The project ──────────────────────────────────────────────────────────────


def _find_project() -> tuple[Path, dict]:
    folders = [ROOT, *sorted(p for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith("."))]
    for folder in folders:
        file = folder / "pyproject.toml"
        if file.is_file():
            data = tomllib.loads(file.read_text(encoding="utf-8"))
            if "launcher" in data.get("tool", {}):
                return folder, data
    sys.exit(f"No pyproject.toml with [tool.launcher] in {ROOT}.")


PROJECT, _pyproject = _find_project()
CONFIG: dict = _pyproject["tool"]["launcher"]
TITLE: str = CONFIG["title"]
VENV = PROJECT / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if WINDOWS else "bin/python")
LOCK = PROJECT / "uv.lock"
EXPORT = PROJECT / CONFIG["export"] if "export" in CONFIG else None  # the same versions for pip, if something needs that
# "complete", or "working" while uv changes .venv. Still "working" later: that was interrupted.
STATE = VENV / "launcher-state"
UNDO = VENV / "before-update.json"  # exists during an update: everything needed to go back
FRONTEND = (PROJECT / CONFIG["frontend"]).resolve() if "frontend" in CONFIG else None
STARTER = Path(os.environ.get("LAUNCHER_STARTER") or ROOT / ("run.bat" if WINDOWS else "run.sh"))
STARTER_NAME = STARTER.name if WINDOWS else f"./{STARTER.name}"
UV = os.environ.get("UV") or shutil.which("uv") or "uv"


def _clean_environment() -> dict[str, str]:
    """The environment without what "uv run" has added for this script."""
    env = dict(os.environ)
    own = env.pop("VIRTUAL_ENV", None)
    for name in ("UV_RUN_RECURSION_DEPTH", "LAUNCHER_WINDOW", "LAUNCHER_OLD_COMMIT"):
        env.pop(name, None)
    if own:
        bin_dir = str(Path(own) / ("Scripts" if WINDOWS else "bin"))
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if p != bin_dir)
    env["UV_PROJECT_ENVIRONMENT"] = str(VENV)
    return env


ENV = _clean_environment()


def uv(*args: str, capture: bool = False) -> subprocess.CompletedProcess:
    plain = ["--color", "never"] if capture else []  # FORCE_COLOR would put codes into what is read here
    return subprocess.run(
        [UV, *plain, *args], cwd=PROJECT, env=ENV, text=True, encoding="utf-8", errors="replace", capture_output=capture
    )


def _command(name: str) -> list[str]:
    """A command from [tool.launcher]; "python" is the one in .venv."""
    command = list(CONFIG[name])
    if command[0] == "python":
        command[0] = str(PYTHON)
    return command


def app(name: str, *args: str, quiet: bool = False) -> int:
    """Run one of the project's own commands and return its exit code."""
    env = ENV | {"LAUNCHER_YES": "1" if assume_yes else ""}
    if name in ("setup", "deploy"):  # Ctrl+C ends only the questions, not the installation around them
        return wait_for([*_command(name), *args], cwd=PROJECT, env=env)
    return subprocess.run([*_command(name), *args], cwd=PROJECT, env=env, capture_output=quiet).returncode


def wait_for(command: list[str], **options) -> int:
    """Run something that handles Ctrl+C itself, and wait until it is really over."""
    previous = signal.signal(signal.SIGINT, lambda *_: None)
    try:
        return subprocess.run(command, **options).returncode
    finally:
        signal.signal(signal.SIGINT, previous)


@contextlib.contextmanager
def alone() -> Iterator[None]:
    """Nobody else may change or start the program meanwhile, for example with a click on its icon."""
    name = hashlib.sha256(f"{Path.home()} {ROOT}".encode(errors="replace")).hexdigest()[:16]
    with open(Path(tempfile.gettempdir(), f"launcher-{name}.lock"), "a+b") as file:
        deadline = time.monotonic() + 5  # Another start needs only a moment
        while True:
            file.seek(0)
            try:
                if WINDOWS:
                    import msvcrt

                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    fail(f"{TITLE} is being installed, updated or uninstalled in another window.")
                time.sleep(0.1)
        try:
            yield
        finally:
            if WINDOWS:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


# ── State ────────────────────────────────────────────────────────────────────


def check_uv() -> None:
    needed = re.fullmatch(r">=\s*([\d.]+)", _pyproject["tool"].get("uv", {}).get("required-version", ""))
    found = re.search(r"\d+(\.\d+)+", uv("--no-config", "--version", capture=True).stdout)
    if not needed or not found or _numbers(found[0]) >= _numbers(needed[1]):
        return
    warn(f"uv {found[0]} is too old, {TITLE} needs {needed[1]} or newer.")
    if confirm("Update uv now?") and uv("--no-config", "self", "update").returncode == 0:
        return
    fail("Please update uv the way it was installed (for example with your package manager) and try again.")


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def is_installed() -> bool:
    return PYTHON.exists() and STATE.exists() and frontend_state() != "missing"


def packages_match() -> bool:
    """Whether .venv has the Python and all packages from uv.lock. Works offline."""
    return STATE.exists() and STATE.read_text() == "complete" and uv("sync", "--frozen", "--check", "--no-dev", "--inexact", "--offline", capture=True).returncode == 0


def frontend_state() -> str:
    """ "ok", "missing" or "old" (older than its source code)."""
    if FRONTEND is None:
        return "ok"
    built = FRONTEND / "dist" / "index.html"
    if not built.exists():
        return "missing"
    if not (FRONTEND / "package.json").exists() or not shutil.which("npm"):
        return "ok"  # a release with the finished interface, or no way to build it
    age = built.stat().st_mtime
    skipped = {"node_modules", "dist", "coverage", "test-results", "playwright-report"}
    for folder, names, files in os.walk(FRONTEND):
        names[:] = [n for n in names if n not in skipped and not n.startswith(".")]
        for file in files:
            if not file.endswith(".tsbuildinfo") and os.stat(os.path.join(folder, file)).st_mtime > age:
                return "old"
    return "ok"


def is_running() -> bool:
    return "status" in CONFIG and PYTHON.exists() and app("status", quiet=True) == 0


def stop_first(reason: str) -> None:
    if is_running():
        if not confirm(f"{TITLE} is running and has to be stopped before {reason}. Stop it now?"):
            fail("Nothing was changed.")
        if app("stop") != 0:
            fail(f"{TITLE} could not be stopped. Please close it and try again.")
        if reason != "uninstalling":
            info(f"Start {TITLE} again afterwards.")
    elif _seems_open() and not confirm(f"{TITLE} seems to be open. Please close it first. Go on?"):
        fail("Nothing was changed.")


def _seems_open() -> bool:
    """Windows lets nobody write to a program that is running. Other systems do not mind."""
    if not WINDOWS or not PYTHON.exists():
        return False
    try:
        with PYTHON.open("r+b"):
            return False
    except OSError:
        return True


def remind_to_close() -> None:
    if "status" not in CONFIG and PYTHON.exists():
        info(f"Please close {TITLE} first if it is open.")


# ── Packages ─────────────────────────────────────────────────────────────────


def sync() -> bool:
    """Bring .venv to the versions in uv.lock. Packages installed by hand stay.

    If uv is interrupted while it copies a package, it takes the package for installed ever after. So
    everything is installed again unless the last time was a success.
    """
    if VENV.is_dir() and not (VENV / "pyvenv.cfg").exists():
        warn("The folder .venv is not a complete environment.")
        if not confirm("Delete it and create it again?"):
            return False
        shutil.rmtree(VENV)
    again = ["--reinstall"] if VENV.exists() and not (STATE.exists() and STATE.read_text() == "complete") else []
    if STATE.exists():
        STATE.write_text("working")
    if uv("sync", "--locked", "--no-dev", "--inexact", *again).returncode != 0:
        return False
    STATE.write_text("complete")
    return True


def installed() -> dict[str, str]:
    result = uv("pip", "list", "--format", "json", "--python", str(PYTHON), capture=True)
    if result.returncode != 0:
        fail(f"The installed packages could not be listed:\n{result.stderr}")
    return {p["name"]: p["version"] for p in json.loads(result.stdout)}


def locked_names(lock: str) -> set[str]:
    return {p["name"] for p in tomllib.loads(lock)["package"]}


def remove_packages(names: set[str]) -> None:
    if names := names & installed().keys():
        uv("pip", "uninstall", "--quiet", "--python", str(PYTHON), *sorted(names))


def conflicts() -> dict[str, str]:
    """Requirements that are not met -> the whole message, which also has the version that is there."""
    result = uv("pip", "check", "--python", str(PYTHON), capture=True)
    lines = result.stderr.splitlines() + result.stdout.splitlines()
    return {line.partition(", but")[0]: line for line in lines if line.startswith("The package")}


def passes_check() -> bool:
    return "check" not in CONFIG or app("check") == 0


def restore_packages() -> None:
    """Go back to the versions before the update, and only say so if it is true."""
    heading("Going back to the previous versions")
    undo = json.loads(UNDO.read_text(encoding="utf-8"))
    LOCK.write_bytes(undo["lock"].encode())
    done = sync()
    if done:
        remove_packages(installed().keys() - undo["packages"].keys())
        done = installed() == undo["packages"] and (not undo["worked"] or passes_check())
    if not done:
        fail(
            "Going back did not work completely, see the messages above.\n"
            f"  Close {TITLE} and run {STARTER_NAME} again, then it is tried once more."
        )
    UNDO.unlink()
    ok("The previous versions are back" + (", and they work." if undo["worked"] else "."))


def keep_new_versions() -> None:
    if EXPORT and uv("export", "--quiet", "--frozen", "--no-dev", "--no-emit-project", "--output-file", CONFIG["export"]).returncode != 0:
        warn(f"{CONFIG['export']} could not be written, so it still has the old versions.")
    UNDO.unlink()


def finish_interrupted_update() -> None:
    if not UNDO.exists():
        return
    warn("The last update was interrupted.")
    if not confirm("Go back to the versions from before that update?"):
        if INTERACTIVE:
            keep_new_versions()  # do not ask again
        return
    stop_first("going back")
    current = LOCK.read_bytes()
    LOCK.write_bytes(json.loads(UNDO.read_text(encoding="utf-8"))["lock"].encode())
    if uv("lock", "--check", capture=True).returncode != 0:  # pyproject.toml is a newer one by now
        LOCK.write_bytes(current)
        UNDO.unlink()
        info(f"They do not fit to this version of {TITLE} any more.")
        return
    restore_packages()


def update_packages() -> None:
    heading("Looking for newer packages")
    plan = uv("lock", "--upgrade", "--dry-run", capture=True)
    if plan.returncode != 0:
        print(plan.stderr, file=sys.stderr)
        fail("uv could not work out which packages fit together. The packages stay as they are.")
    changes = [x for x in plan.stderr.splitlines() + plan.stdout.splitlines() if x.startswith(("Update", "Add", "Remove"))]
    if not changes:
        ok("All packages are up to date.")
        return
    info("These versions fit together:")
    for change in changes:
        info(f"  {change}")
    info("They are tested after installing. If something does not work, the current versions come back.")
    remind_to_close()
    if not confirm("Install them?"):
        info("The packages stay as they are.")
        return

    stop_first("updating")
    worked_before = passes_check()
    if not worked_before:
        warn("The check already fails before the update. The update may solve that.")
    before, known_conflicts = installed(), conflicts()
    old_lock = LOCK.read_bytes().decode()
    new_undo = UNDO.with_suffix(".tmp")
    new_undo.write_text(json.dumps({"lock": old_lock, "packages": before, "worked": worked_before}), encoding="utf-8")
    new_undo.replace(UNDO)
    problem, suspicious = "", False
    try:
        if uv("lock", "--upgrade").returncode != 0 or not sync():
            problem = "Installing did not work."
        else:
            remove_packages(locked_names(old_lock) - locked_names(LOCK.read_text(encoding="utf-8")))
            suspicious = True
            if new := [line for need, line in conflicts().items() if need not in known_conflicts]:
                problem = "Some packages do not fit together:\n  " + "\n  ".join(sorted(new))
            elif not passes_check():
                problem = "The packages are installed, but the check failed."
                if not worked_before:
                    keep_new_versions()
                    fail(f"{problem} It failed before the update as well, so the update is not the cause. The new versions stay.")
    except KeyboardInterrupt:
        problem, suspicious = "Cancelled.", False
    if not problem:
        keep_new_versions()
        ok("The packages are up to date and work.")
        return

    print()
    warn(problem)
    changed = [f"{name} {before.get(name, '(new)')} -> {v}" for name, v in installed().items() if before.get(name) != v] if suspicious else []
    restore_packages()
    fail("The update was undone." + (" One of these changes is the cause:\n  " + ", ".join(changed) if changed else ""))


# ── The program's own code ───────────────────────────────────────────────────


def git(*args: str) -> subprocess.CompletedProcess:
    env = ENV | {"GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(["git", *args], cwd=ROOT, env=env, text=True, encoding="utf-8", errors="replace", capture_output=True)


def _reason(result: subprocess.CompletedProcess) -> str:
    return (result.stderr.strip().splitlines() or ["unknown reason"])[-1]


def update_code() -> str:
    """Offer the new commits of a git checkout. Returns the old commit if the new ones are in place, else ""."""
    heading(f"Looking for a new version of {TITLE}")
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        info("This copy was not fetched with git, so a new version has to be downloaded by hand.")
        return ""
    for step in (("rev-parse", "@{upstream}"), ("fetch", "--quiet")):
        if (result := git(*step)).returncode != 0:
            warn(f"Git cannot look for one: {_reason(result)}")
            return ""
    commits = git("log", "--format=%h %s", "HEAD..@{upstream}").stdout.splitlines()
    if not commits:
        ok("This is the newest version.")
        return ""
    info(f"{len(commits)} new change(s):")
    for commit in commits[:10]:
        info(f"  {commit}")
    if len(commits) > 10:
        info(f"  ... and {len(commits) - 10} more")

    own = {file.relative_to(ROOT).as_posix(): file for file in (LOCK, EXPORT) if file}  # what package updates change
    edited = git("diff", "--name-only", "HEAD").stdout.splitlines()
    if git("merge-base", "--is-ancestor", "HEAD", "@{upstream}").returncode != 0:
        warn("You have commits of your own here, so the new version is not fetched. Please merge it yourself.")
        return ""
    if others := [name for name in edited if name not in own]:
        warn("You have changed files here, so the new version is not fetched: " + ", ".join(others[:5]))
        info("Commit or undo the changes, then update again.")
        return ""
    if not confirm("Get the new version?"):
        return ""
    if edited:
        info(f"Different because of an earlier package update: {', '.join(edited)}. The new version brings its own.")
        if not confirm(f"Reset {' and '.join(edited)}?"):
            return ""
    stop_first("updating")
    old_commit, old_files = git("rev-parse", "HEAD").stdout.strip(), {name: own[name].read_bytes() for name in edited}
    if edited:
        git("checkout", "HEAD", "--", *edited)
    if (result := git("merge", "--ff-only", "@{upstream}")).returncode != 0:
        for name, content in old_files.items():
            own[name].write_bytes(content)
        warn(f"Git could not take over the new version:\n{result.stderr.strip()}")
        return ""
    ok("The new version is here.")
    return old_commit


def finish_new_version(old_commit: str) -> None:
    """Install what the new code needs and check it. If that fails, offer the old code again."""
    heading("Installing what the new version needs")
    problem = "Cancelled."
    try:
        if not sync():
            problem = "The packages could not be installed, see the messages above."
        else:
            old_lock = git("show", f"{old_commit}:{LOCK.relative_to(ROOT).as_posix()}").stdout
            remove_packages(locked_names(old_lock) - locked_names(LOCK.read_text(encoding="utf-8")) if old_lock else set())
            build_frontend()
            install_system([t for t in CONFIG.get("system", []) if t.get("required")])
            problem = "" if passes_check() else "The check of the new version failed, see the messages above."
    except Stop as stop:
        problem = str(stop)
    except KeyboardInterrupt:
        print()
    if not problem:
        for line in conflicts().values():
            warn(f"{line}. You have probably installed it by hand.")
        ok("The new version is installed and works.")
        return

    warn(problem)
    if not confirm("Go back to the previous version?"):
        fail(f"The new version stays, but may not work. {STARTER_NAME} --install tries to repair it.")
    if (result := git("reset", "--keep", old_commit)).returncode != 0:
        fail(f"Git could not go back: {_reason(result)}")
    if not sync():
        fail(f"The previous version is back, but not its packages. Run {STARTER_NAME} --install.")
    build_frontend()
    if not passes_check():
        fail("The previous version is back, but its check fails as well, so the new version is not the cause.")
    fail("The previous version is back and works.")


# ── Web interface, system programs, shortcut ─────────────────────────────────


def build_frontend() -> None:
    if FRONTEND is None or frontend_state() == "ok":
        return
    heading("Building the web interface")
    if not (FRONTEND / "package.json").exists():
        fail(f"The web interface is missing in {FRONTEND}. Please download {TITLE} again.")
    npm = shutil.which("npm")
    if npm is None:
        install_system([NODE])
        npm = shutil.which("npm") or fail("Node.js is missing. Install it from https://nodejs.org and try again.")
    needed = CONFIG.get("node", "0")
    version = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip()
    if _numbers(version) < _numbers(needed):
        fail(f"Node.js {version} is too old, {needed} or newer is needed: https://nodejs.org")
    marker, lock = FRONTEND / "node_modules" / ".package-lock.json", FRONTEND / "package-lock.json"
    if not marker.exists() or marker.stat().st_mtime < lock.stat().st_mtime:
        if subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=FRONTEND, env=ENV).returncode != 0:
            fail("npm could not install the packages for the web interface.")
    if subprocess.run([npm, "run", "build"], cwd=FRONTEND, env=ENV).returncode != 0:
        fail("The web interface could not be built.")
    ok("The web interface is ready.")


def _package_manager() -> str | None:
    names = ["winget"] if WINDOWS else ["brew"] if MACOS else ["pacman", "apt-get", "dnf"]
    return next((n.removesuffix("-get") for n in names if shutil.which(n)), None)


def _missing_packages(manager: str, packages: list[str]) -> list[str]:
    query = {"pacman": ["pacman", "-T"], "apt": ["dpkg", "-s"], "dnf": ["rpm", "-q"], "brew": ["brew", "list"]}.get(manager)
    if query is None:
        return packages
    return [p for p in packages if subprocess.run([*query, p], capture_output=True).returncode != 0]


def _refresh_path() -> None:
    """Windows gives a new PATH only to programs that start later."""
    if not WINDOWS:
        return
    import winreg

    places = [
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, "Environment"),
    ]
    known = ENV["PATH"].split(os.pathsep)
    for root, key in places:
        try:
            with winreg.OpenKey(root, key) as opened:
                value = winreg.ExpandEnvironmentStrings(winreg.QueryValueEx(opened, "Path")[0])
        except OSError:
            continue
        known += [p for p in value.split(os.pathsep) if p and p not in known]
    ENV["PATH"] = os.environ["PATH"] = os.pathsep.join(known)
    find_folders()


def find_folders() -> None:
    """Some Windows installers, like the one of Tesseract, do not add their folder to PATH."""
    if not WINDOWS:
        return
    user = os.environ.get("LOCALAPPDATA", "")
    places = [os.environ.get("ProgramFiles", ""), user, user and os.path.join(user, "Programs")]
    known = ENV["PATH"].split(os.pathsep)
    for tool in CONFIG.get("system", []):
        folders = [os.path.join(place, tool["folder"]) for place in places if place] if "folder" in tool else []
        known += [f for f in folders if os.path.isdir(f) and f not in known]
    ENV["PATH"] = os.environ["PATH"] = os.pathsep.join(known)


def install_system(tools: list[dict]) -> None:
    """Offer programs and libraries that do not come from PyPI."""
    manager = _package_manager()
    for tool in tools:
        if "needs" in tool and not shutil.which(tool["needs"]):
            continue
        packages = tool.get(manager, "").split() if manager else []
        if "command" in tool:
            if shutil.which(tool["command"]):
                continue
        elif not packages or not (packages := _missing_packages(manager, packages)):
            continue  # libraries that this system has, or does not need
        need = "is missing" if tool.get("required") else "is missing (optional)"
        warn(f"{tool['name']} {need}: {tool['why']}.")
        if not packages:
            info(f"Please install {tool['name']} yourself.")
            continue
        sudo = [] if WINDOWS or MACOS or os.geteuid() == 0 else ["sudo"] if INTERACTIVE else ["sudo", "-n"]
        unasked = ["--noconfirm"] if manager == "pacman" else []
        command = {
            "pacman": [*sudo, "pacman", "-S", "--needed", *unasked, *packages],
            "apt": [*sudo, "apt-get", "install", "-y", *packages],
            "dnf": [*sudo, "dnf", "install", "-y", *packages],
            "brew": ["brew", "install", *packages],
            "winget": [
                "winget", "install", "--exact", "--source", "winget",
                "--accept-package-agreements", "--accept-source-agreements", "--id", *packages,
            ],
        }[manager]
        info(f"Command: {' '.join(command)}")
        if not confirm(f"Install {tool['name']} now?", default=bool(tool.get("required"))):
            continue
        if manager == "apt":
            subprocess.run([*sudo, "apt-get", "update", "-qq"])
        if subprocess.run(command).returncode == 0:
            _refresh_path()
            ok(f"{tool['name']} is installed.")
        else:
            warn(f"{tool['name']} could not be installed.")


def _points_here(shortcut: Path) -> bool:
    """Not so if it starts a copy of the program in another folder."""
    content, folder = shortcut.read_bytes(), str(ROOT)
    texts = (folder.encode(), _desktop_quote(folder)[1:-1].encode(), shlex.quote(folder).strip("'").encode(), folder.encode("utf-16-le"))
    # The path has to end there: "demo-main" is not "demo". In a .lnk, the length of the next text follows.
    return any(re.search(re.escape(text) + rb"""([/\\"'\x00-\x1f;]|$)""", content) for text in texts)


def _shortcuts() -> list[Path]:
    name = TITLE.replace(" ", "")
    if WINDOWS:
        # Asking Windows, because OneDrive may have moved the desktop
        ask = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; 'Programs', 'Desktop' | % { [Environment]::GetFolderPath($_) }"
        found = subprocess.run(["powershell", "-NoProfile", "-Command", ask], capture_output=True, encoding="utf-8").stdout
        return [Path(folder, f"{name}.lnk") for folder in found.splitlines() if folder]
    if MACOS:
        return [Path.home() / "Desktop" / f"{name}.command"]
    menu = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "applications"
    found = [menu / f"{name}.desktop"]
    if shutil.which("xdg-user-dir"):
        desktop = Path(subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True).stdout.strip())
        if desktop.is_dir() and desktop != Path.home():
            found.append(desktop / f"{name}.desktop")
    return found


def _desktop_quote(text: str) -> str:
    """Quote for Exec=: once for the argument, once for the value of the key."""
    for char in '\\"$`':
        text = text.replace(char, "\\" + char)
    return '"' + text.replace("%", "%%").replace("\\", "\\\\") + '"'


def create_shortcut() -> None:
    if "shortcut" not in CONFIG:
        return
    files = _shortcuts()
    where = "Start menu and the desktop" if WINDOWS else "desktop" if MACOS else "application menu and the desktop"
    present = [f for f in files if f.exists()]
    if not present:
        if not confirm(f"Add {TITLE} to the {where}?"):
            return
    elif all(_points_here(f) for f in present):
        files = present  # not where the user has deleted it
    elif not confirm(f"{TITLE} is already in the {where}, but starts from another folder. Replace it?"):
        return
    options = CONFIG["shortcut"]
    icon = (PROJECT / options.get("icon", "")).resolve()
    try:
        for file in files:
            file.parent.mkdir(parents=True, exist_ok=True)
            if WINDOWS:  # which knows only .ico, so that has to be next to the other one
                ico = icon.with_suffix(".ico")
                _windows_shortcut(file, ico if ico.is_file() else None)
                continue
            if MACOS:
                file.write_text(f"#!/bin/bash\nexec {shlex.quote(str(STARTER))} --start\n", encoding="utf-8")
            else:
                file.write_text(
                    "[Desktop Entry]\nType=Application\n"
                    f"Name={TITLE}\n"
                    f"Exec={'env LAUNCHER_WINDOW=1 ' if options.get('terminal') else ''}{_desktop_quote(str(STARTER))} --start\n"
                    + (f"Icon={str(icon).replace(chr(92), chr(92) * 2)}\n" if icon.is_file() else "")
                    + f"Terminal={'true' if options.get('terminal') else 'false'}\n"
                    f"Categories={options.get('categories', 'Utility;')}\n",
                    encoding="utf-8",
                )
            file.chmod(0o755)
        ok(f"{TITLE} is in the {where}.")
    except (OSError, subprocess.CalledProcessError) as error:
        warn(f"The shortcut could not be created: {error}")


def _windows_shortcut(file: Path, icon: Path | None) -> None:
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK_FILE);"
        "$s.TargetPath = $env:LNK_TARGET; $s.Arguments = '--start'; $s.WorkingDirectory = $env:LNK_DIR;"
        "if ($env:LNK_ICON) { $s.IconLocation = $env:LNK_ICON }; $s.Save()"
    )
    env = ENV | {"LNK_FILE": str(file), "LNK_TARGET": str(STARTER), "LNK_DIR": str(ROOT), "LNK_ICON": str(icon or "")}
    subprocess.run(["powershell", "-NoProfile", "-Command", script], env=env, check=True)


# ── What the user can choose ─────────────────────────────────────────────────


def install() -> None:
    """The first time, or to repair: then all packages are installed again."""
    heading(f"Installing {TITLE}")
    size = f", download: {CONFIG['download']}" if "download" in CONFIG else ""
    info(f"All packages go into {VENV}{size}.")
    info("Python comes from uv, which downloads it for your user if necessary.")
    if FRONTEND is not None and frontend_state() != "ok":
        info("The web interface is built.")
    info("Everything else outside of this folder is only changed after a question of its own.")
    remind_to_close()
    if not confirm("Install now?"):
        fail("Nothing was changed.")
    with alone():
        stop_first("installing")
        install_system(CONFIG.get("system", []))
        heading("Installing Python and the packages")
        if STATE.exists():
            STATE.write_text("working")
        if not sync():
            fail(
                "The packages could not be installed, see the messages above. Usual reasons:\n"
                f"  no internet connection, or {TITLE} is still open."
            )
        build_frontend()
        heading("Checking the installation")
        if not passes_check():
            fail("The packages are installed, but the check failed. See the messages above.")
        ok("Everything works.")
        if "setup" in CONFIG:
            settings()
        create_shortcut()
    print()
    ok(f"{TITLE} is installed. From now on, {STARTER_NAME} starts, updates and uninstalls it.")


def settings() -> None:
    stop_first("changing the settings")
    heading("Settings")
    if app("setup") != 0:
        warn(f"The settings are not complete. You can go on later: {STARTER_NAME}, then Settings.")


def repair() -> bool:
    """After "git pull", a new Python or an interrupted installation. False if the user does not want it."""
    if not packages_match():
        problem = "The installed packages are incomplete, or not the ones this version needs."
        if not INTERACTIVE and not assume_yes:
            fail(f"{problem} Run {STARTER} in a terminal, or add --yes.")
        warn(problem)
        if not confirm("Install the right ones now?"):
            return False
        stop_first("installing them")
        if not sync():
            fail("The packages could not be installed, see the messages above.")
    if frontend_state() == "old":
        warn("The web interface is older than its source code.")
        if confirm("Build it again now?"):
            build_frontend()
    return True


def deploy(offer: bool = False) -> None:
    """Copy the program to the computer on which it really runs. The command shows what is new and asks."""
    if offer and (assume_yes or not INTERACTIVE):
        return
    heading("Deploying")
    if app("deploy", *(["--offer"] if offer else [])) != 0:
        warn(f"Not deployed, see above. You can do it later: {STARTER_NAME}, then Deploy.")


def confirm_start() -> bool:
    if "deploy" in CONFIG:
        return confirm(f"Start {TITLE} here? It must not run on two computers at the same time.", default=False)
    return confirm(f"Start {TITLE} now?")


def start(args: list[str]) -> int:
    """Run the program. Paths are made absolute, because it runs in the project folder."""
    args = [os.path.abspath(a) if not a.startswith("-") and os.path.exists(a) else a for a in args]
    command = [*_command("start"), *args]
    if INTERACTIVE and not args:
        info(f"Please leave this window open. Closing it also ends {TITLE}." if _has_own_window() else f"To end {TITLE}, press Ctrl+C or close this window.")
    sys.stdout.flush()
    if WINDOWS:
        return wait_for(command, cwd=PROJECT, env=ENV)
    if INTERACTIVE or WINDOW_CLOSES:
        return _run_in_terminal(command)
    os.chdir(PROJECT)
    os.execvpe(command[0], command, ENV)


def _has_own_window() -> bool:
    return not CONFIG.get("shortcut", {"terminal": True}).get("terminal")


class _Closed(Exception):
    """The terminal is gone."""


def _run_in_terminal(command: list[str]) -> int:
    """Run the program and wait for it. Closing the terminal does the same as Ctrl+C, so the program can finish its work.

    The signal for a closed terminal (SIGHUP) would cut it off, so the program ignores that one. It also has to outlive
    the terminal, because Konsole kills what it has started after one second.
    """
    process, closed = None, False

    def on_close(*_) -> None:
        nonlocal closed
        first, closed = not closed, True
        if first and process:
            raise _Closed

    handlers = {
        signal.SIGHUP: on_close,
        signal.SIGTERM: lambda *_: process and process.terminate(),  # it was meant for the program
        signal.SIGINT: lambda *_: None,  # Ctrl+C reaches the program by itself
    }
    previous = {number: signal.signal(number, handler) for number, handler in handlers.items()}
    try:
        process = subprocess.Popen(command, cwd=PROJECT, env=ENV, preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
        if closed:
            raise _Closed
        return process.wait()
    except _Closed:
        signal.signal(signal.SIGTERM, lambda *_: None)
        # To the whole group, like Ctrl+C, because the program may have started others. Qt does not listen to Ctrl+C.
        for number in (signal.SIGTERM if _has_own_window() else signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
            os.killpg(0, number)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(PATIENCE)
                break
        os.killpg(0, signal.SIGTERM)  # what the program has left behind
        os._exit(128 + signal.SIGHUP)  # nobody is there to read anything
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def update(from_menu: bool = False) -> None:
    old_commit = os.environ.get("LAUNCHER_OLD_COMMIT", "")
    if not old_commit:
        with alone():
            new_from = update_code()
        if new_from:
            # This file may be new as well, so the new one goes on.
            launcher = [sys.executable, str(Path(__file__).resolve())]
            sys.stdout.flush()
            code = wait_for([*launcher, *(["--yes"] if assume_yes else []), "--update"], env=os.environ | {"LAUNCHER_OLD_COMMIT": new_from})
            sys.exit(wait_for(launcher) if from_menu else code)
    with alone():
        if old_commit:
            finish_new_version(old_commit)
        elif not repair():
            fail("The packages stay as they are.")
        update_packages()
    if "deploy" in CONFIG:
        deploy(offer=True)


def uninstall() -> None:
    heading(f"Uninstalling {TITLE}")
    shortcuts = [f for f in _shortcuts() if f.exists() and _points_here(f)] if "shortcut" in CONFIG else []
    folders = [VENV] if VENV.exists() else []
    if FRONTEND is not None and (FRONTEND / "package.json").exists():
        folders += [f for f in (FRONTEND / "node_modules", FRONTEND / "dist") if f.exists()]
    info("This is removed:")
    for path in (*folders, *shortcuts):
        info(f"  {path}")
    if CONFIG.get("keeps"):
        info(f"This stays: {CONFIG['keeps']}")
    info("uv and its downloads stay, because other programs may use them.")
    if "uninstall" in CONFIG and not PYTHON.exists():
        info(f"{TITLE} cannot run, so its settings and all other files stay as well.")
    remind_to_close()
    # "--uninstall --yes" is clear enough; without --yes, Enter means no.
    if not assume_yes and not confirm("Uninstall now?", default=False):
        fail("Nothing was changed.")
    with alone():
        stop_first("uninstalling")
        if "uninstall" in CONFIG and PYTHON.exists() and app("uninstall") != 0:
            warn(f"{TITLE}'s own part of this was cancelled or did not work, see above.")
            if not assume_yes and not confirm("Remove the rest of the installation anyway?", default=False):
                fail("The installation is still there.")
        STATE.unlink(missing_ok=True)
        try:
            for folder in folders:
                shutil.rmtree(folder)
        except OSError as error:
            fail(f"Not everything could be deleted: {error}\n  Close {TITLE} and uninstall again.")
        for file in shortcuts:
            file.unlink(missing_ok=True)
    ok(f"{TITLE} is uninstalled.")
    info(f"To remove the rest as well, delete the folder {ROOT}. Look for files of your own in it first.")


def menu() -> int:
    while True:
        running = is_running()
        heading(f"{TITLE}{' (running)' if running else ''}")
        info(f"[Enter] Start{' here' if 'deploy' in CONFIG else ''}")
        if "deploy" in CONFIG:
            info("[d]     Deploy")
        info("[u]     Update")
        if "setup" in CONFIG:
            info("[s]     Settings")
        if running:
            info("[t]     Stop")
        info("[x]     Uninstall")
        info("[q]     Quit")
        try:
            choice = input("  Your choice: ").strip().lower()
        except EOFError:
            print()
            return 0
        try:
            if choice in ("", "start"):
                if "deploy" in CONFIG and not confirm_start():
                    continue
                with alone():
                    repair()
                return start([])
            elif choice in ("d", "deploy") and "deploy" in CONFIG:
                deploy()
            elif choice in ("u", "update"):
                update(from_menu=True)
            elif choice in ("s", "settings") and "setup" in CONFIG:
                settings()
            elif choice in ("t", "stop") and running:
                app("stop")
            elif choice in ("x", "uninstall"):
                uninstall()
                return 0
            elif choice in ("q", "quit"):
                return 0
            else:
                info("Please type one of the letters above, or only Enter.")
        except Stop as stop:
            print()
            warn(str(stop))


def main(args: list[str]) -> int:
    global assume_yes
    commands = {"--start", "--install", "--update", "--uninstall", "--help"}
    command = ""
    while args and (args[0] == "--yes" or (args[0] in commands and not command)):
        if args[0] == "--yes":
            assume_yes = True
        else:
            command = args[0]
        args = args[1:]
        if command == "--start":
            break
    if command == "--help":
        print(HELP.format(starter=STARTER_NAME, title=TITLE), end="")
        return 0
    if command in ("--install", "--update", "--uninstall") and args:
        fail(f"Unknown option: {args[0]} (see {STARTER_NAME} --help)")
    find_folders()
    if "LAUNCHER_OLD_COMMIT" not in os.environ and (not is_installed() or command != "--start" and not args):
        banner()

    if command == "--uninstall":
        uninstall()
        return 0
    for name in ("status", "stop"):
        if args and CONFIG.get(name) == [*CONFIG["start"], *args]:
            return app(name) if PYTHON.exists() else fail(f"{TITLE} is not installed.")
    check_uv()
    with alone():
        finish_interrupted_update()
    if command == "--install" or not is_installed():
        if command != "--install" and not INTERACTIVE and not assume_yes:
            fail(f"{TITLE} is not installed. Run {STARTER} in a terminal, or add --yes.")
        install()
        if command == "--update" or command == "--install" and not INTERACTIVE:
            return 0
        if command == "--start" or args:
            return start(args)
        if "deploy" in CONFIG:
            deploy(offer=True)
        return start([]) if not assume_yes and confirm_start() else 0
    if command == "--update":
        update()
        return 0
    if "deploy" in CONFIG and not command and not args and (not INTERACTIVE or assume_yes):
        fail(f"{TITLE} was not started, because it must not run on two computers at the same time. To start it here: {STARTER} --start")
    if command == "--start" or args or not INTERACTIVE or assume_yes:
        with alone():
            repair()
        return start(args)
    return menu()


def _run() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    if WINDOWS:
        os.system("")  # switches colours on in the old console
    try:
        return main(sys.argv[1:])
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except Stop as stop:
        message = str(stop)
    except OSError as error:  # a full disk, or a file that is in use
        message = f"That did not work: {error}"
    except Exception as error:
        traceback.print_exc()
        message = f"Error in the launcher: {error!r}"
    print(f"\n{message}", file=sys.stderr)
    # Started from a menu entry, nobody sees the line above.
    if not sys.stderr.isatty() and shutil.which("notify-send") and (ENV.get("DISPLAY") or ENV.get("WAYLAND_DISPLAY")):
        subprocess.run(["notify-send", TITLE, message])
    return 1


if __name__ == "__main__":
    code = _run()
    # Not after Ctrl+C, which has other numbers on Windows and for a program that ends by the signal, and not after "Stop"
    if code not in (0, 130, -signal.SIGINT, -signal.SIGTERM, 0xC000013A) and WINDOW_CLOSES and INTERACTIVE:
        with contextlib.suppress(EOFError, KeyboardInterrupt):
            input("\nPress Enter to close this window. ")
    sys.exit(128 - code if code < 0 else code)
