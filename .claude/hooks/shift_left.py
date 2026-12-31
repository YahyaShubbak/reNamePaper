"""Checks Claude Code's work as early as possible ("shift left"). Claude Code starts this, see .claude/settings.json.

The same file is in several projects. The original is in the folder `launcher` next to them: change it there and copy it
with `sync.py`. What is special about a project is in shift_left.json next to this file:

    protected   files that must not be edited by hand, and why (before an edit)
    edit        quick checks of single files (after an edit, and at the end for everything that was changed)
    stop        tests (when Claude wants to finish)

A check has `files` (patterns; without "/" they fit in every folder, "!" excludes), `run` (the command) and optionally
`cwd`, `env` (null removes a variable) and `timeout` in seconds. In `run`, "{files}" stands for the changed files and
"{ruff}" for ruff in the version of uv.lock.

Only what changed since the session began is checked, no matter whether by an edit, with the shell or in a commit, and
every state only once. A check must therefore not write files that git does not ignore. This is a safety net, not a
lock: it does not prevent changes made with the shell, it does not look into
submodules, and in a new worktree it only notices what follows the first edit or is not committed.

What was found is written to .git/shift-left/log.jsonl, which stays on this computer. `agents/report.py` in `launcher`
shows from it whether a check is worth its time.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from fnmatch import fnmatchcase
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent.parent
CONFIG = ".claude/hooks/shift_left.json"
MAX_OUTPUT = 4000
MAX_ATTEMPTS = 3
MAX_COMMAND = 6000 if os.name == "nt" else 100_000  # characters for file names; cmd.exe takes 8191 in all
MAX_HASHED = 50_000_000
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # git knows it in every repository
# Seconds for all checks together: less than the timeout in settings.json, because Claude Code then ends the hook silently
LIMITS = {"PostToolUse": 130, "Stop": 570}


def git(folder: Path, *args: str) -> str | None:
    done = subprocess.run(["git", *args], cwd=folder, check=False, capture_output=True, text=True,
                          encoding="utf-8", errors="surrogateescape")
    return done.stdout if done.returncode == 0 else None


def find_root(folder: Path) -> Path | None:
    """The project or one of its worktrees. Never another repository: its commands have not been approved."""
    while not folder.is_dir():
        if folder == folder.parent:
            return None
        folder = folder.parent
    query = ("rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir")
    here, project = git(folder, *query), git(PROJECT, *query)
    if not here or not project or here.splitlines()[1] != project.splitlines()[1]:
        return None
    return Path(here.splitlines()[0]).resolve()


def fits(name: str, patterns: list[str]) -> bool:
    def one(pattern: str) -> bool:
        return fnmatchcase(name if "/" in pattern else name.rsplit("/", 1)[-1], pattern)

    return any(one(p) for p in patterns if p[0] != "!") and not any(one(p[1:]) for p in patterns if p[0] == "!")


# ---- What changed since the session began


def file_hash(file: Path) -> str:
    try:
        info = file.stat()
        if info.st_size > MAX_HASHED:
            return f"size {info.st_size}, changed {info.st_mtime_ns}"
        return hashlib.sha256(file.read_bytes()).hexdigest()
    except OSError:
        return "missing"


def names(root: Path, *args: str) -> set[str]:
    output = git(root, *args)
    if output is None:
        raise RuntimeError(f"`git {' '.join(args)}` failed")
    return set(filter(None, output.split("\0")))


def differing(root: Path, commit: str) -> set[str]:
    """Files that differ from this commit, and new ones. Without the commit, that is every file: too much, but not too little."""
    if not commit or git(root, "cat-file", "-e", commit + "^{commit}") is None:
        commit = EMPTY_TREE
    tracked = names(root, "diff", "--name-only", "--no-renames", "-z", commit, "--")
    return tracked | names(root, "ls-files", "--others", "--exclude-standard", "-z")


def snapshot(root: Path) -> dict:
    head = (git(root, "rev-parse", "--verify", "--quiet", "HEAD") or "").strip()
    return {"head": head, "files": {name: file_hash(root / name) for name in sorted(differing(root, head))}}


def changed_since(root: Path, start: dict) -> dict[str, str]:
    known = start["files"]
    now = {name: file_hash(root / name) for name in sorted(differing(root, start["head"]) | known.keys())}
    return {name: found for name, found in now.items() if known.get(name) != found}


def state_file(root: Path, session: str) -> Path:
    folder = Path((git(root, "rev-parse", "--path-format=absolute", "--git-dir") or "").strip()) / "shift-left"
    folder.mkdir(exist_ok=True)
    for old in folder.glob("*.json"):
        if time.time() - old.stat().st_mtime > 30 * 24 * 3600:
            old.unlink(missing_ok=True)
    return folder / (re.sub(r"\W", "_", session) + ".json")


def load(file: Path) -> dict | None:
    try:
        state = json.loads(file.read_text(encoding="utf-8"))
        return state if isinstance(state["start"]["files"], dict) and isinstance(state["start"]["head"], str) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save(file: Path, state: dict) -> None:
    part = file.with_suffix(f".{os.getpid()}")
    part.write_text(json.dumps(state), encoding="utf-8")
    os.replace(part, file)


# ---- Checks


def ruff(folder: Path) -> list[str]:
    """The project's own ruff, or the same version from uv's cache: the launcher installs no development tools."""
    for own in (folder / ".venv/bin/ruff", folder / ".venv/Scripts/ruff.exe"):
        if own.exists():
            return [str(own)]
    lock = folder / "uv.lock"
    found = re.search(r'name = "ruff"\nversion = "([^"]+)"', lock.read_text(encoding="utf-8")) if lock.exists() else None
    return ["uvx", f"ruff@{found[1]}" if found else "ruff"]


def batches(files: list[str], limit: int) -> list[list[str]]:
    parts: list[list[str]] = []
    length = 0
    for file in files:
        length += len(file) + 3  # quotes and a space
        if not parts or length > limit:
            parts.append([])
            length = len(file) + 3
        parts[-1].append(file)
    return parts


def end(process: subprocess.Popen) -> None:
    """Also end what the check has started: uv, npm and npx only start the real program."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], check=False, capture_output=True)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # everything has ended by itself; macOS says it differently
    process.kill()


def execute(command: list[str], folder: Path, env: dict[str, str], timeout: float) -> tuple[int, str]:
    name = str(folder / command[0]) if "/" in command[0] else command[0]
    program = shutil.which(name, path=env.get("PATH"))  # finds npm.cmd on Windows, too
    if not program:
        raise FileNotFoundError(f"{command[0]} was not found")
    if program.lower().endswith((".cmd", ".bat")) and any(re.search(r'[&|<>^%"]', part) for part in command[1:]):
        raise OSError("Windows cannot pass a file name with one of the characters & | < > ^ % to this program")
    process = subprocess.Popen([program, *command[1:]], cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", start_new_session=True)
    try:
        output = process.communicate(timeout=timeout)[0]
    except BaseException:  # the timeout, or Claude Code ends this hook
        end(process)
        raise
    return process.returncode, output.strip()


def run(root: Path, check: dict, changed: list[str], seconds: float) -> tuple[str, str]:
    """Return ("ok" | "failed" | "unknown", what to tell)."""
    folder = root / check.get("cwd", ".")
    shown = " ".join("<files>" if part == "{files}" else part.strip("{}") for part in check["run"])
    parts: list[list[str]] = [[]]
    if "{files}" in check["run"]:
        parts = batches([str(root / name) for name in changed if (root / name).is_file()], MAX_COMMAND)
    env = dict(os.environ)
    for key, value in check.get("env", {}).items():
        env.pop(key, None)
        if value is not None:
            env[key] = value
    timeout = min(check.get("timeout", 120), seconds)
    deadline = time.monotonic() + timeout
    outputs, late = [], ""
    for files in parts:
        if deadline - time.monotonic() < 0.5:
            late = f"`{shown}` was not started, or not for all files, because the time was over."
            break
        command: list[str] = []
        for part in check["run"]:
            command += ruff(folder) if part == "{ruff}" else files if part == "{files}" else [part]
        try:
            code, output = execute(command, folder, env, deadline - time.monotonic())
        except subprocess.TimeoutExpired:
            late = f"`{shown}` was stopped after {timeout:.0f} s, so nothing is known about its result."
            break
        except OSError as error:
            return "failed", f"`{shown}` could not be started: {error}"
        if code:
            outputs.append(f"(exit code {code})\n{output}")
    if not outputs:
        return ("unknown", late) if late else ("ok", "")
    output = "\n".join([*outputs, late]).strip()
    if len(output) > MAX_OUTPUT:
        output = "[...]\n" + output[-MAX_OUTPUT:]
    return "failed", f"`{shown}` in {folder} failed:\n{output}"


def note(root: Path, session: str, kind: str, check: str, result: str, seconds: float, files: list[str], text: str = "") -> None:
    lines = [line.strip() for line in text.splitlines()[1:] if line.strip()]
    telling = [line for line in lines if re.search(r"FAILED|[Ee]rror|^[A-Z]+\d{3}\b", line)] or lines[-1:] or text.splitlines()[:1]
    entry = {"time": time.time(), "session": session, "root": str(root), "kind": kind, "check": check, "result": result, "seconds": round(seconds, 1), "files": files[:5], "what": telling[0][:200] if telling else ""}
    try:
        folder = Path((git(root, "rev-parse", "--path-format=absolute", "--git-common-dir") or "").strip()) / "shift-left"
        folder.mkdir(exist_ok=True)
        with (folder / "log.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry) + "\n")
    except OSError:
        pass  # the checks matter more than their log


def run_all(root: Path, checks: dict[str, list[dict]], changed: list[str], seconds: float, session: str) -> tuple[list[str], list[str]]:
    deadline = time.monotonic() + seconds
    failed, unknown = [], []
    for kind, check in [(kind, check) for kind, some in checks.items() for check in some]:
        matching = [name for name in changed if fits(name, check["files"])]
        if matching:
            began = time.monotonic()
            result, text = run(root, check, matching, deadline - began)
            note(root, session, kind, " ".join(check["run"]), result, time.monotonic() - began, matching, text)
            if result != "ok":
                (failed if result == "failed" else unknown).append(text)
    return failed, unknown


def limit(event: str, config: dict) -> float:
    return config.get("limits", {}).get(event, LIMITS[event])


# ---- Events


def before_edit(root: Path, file: Path, name: str, config: dict, session: str) -> dict:
    target = file.resolve()  # a link to a protected file is protected, too
    both = {name, target.relative_to(root).as_posix() if target.is_relative_to(root) else name}
    for rule in config.get("protected", []):
        if any(fits(one, rule["files"]) for one in both):
            note(root, session, "protected", "protected files", "denied", 0, [name])
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": f"{name} must not be edited here. {rule.get('why', '')}"}}
    return {}


def after_edit(root: Path, name: str, config: dict, session: str) -> dict:
    failed, unknown = run_all(root, {"edit": config.get("edit", [])}, [name], limit("PostToolUse", config), session)
    answer = {"systemMessage": "Shift left: " + " ".join(unknown)} if unknown else {}
    if failed:
        answer |= {"decision": "block", "reason": "\n\n".join([
            f"{name} was saved, but a check failed.", *failed, "Mention problems that were there before your edit, but leave them alone."])}
    return answer


def at_stop(root: Path, data: dict, config: dict) -> dict:
    # Claude is only waiting then. The check follows when they are done.
    if any(task.get("type") in ("subagent", "teammate", "workflow") for task in data.get("background_tasks") or []):
        return {}
    session = data.get("session_id", "")
    file = state_file(root, session)
    head = (git(root, "rev-parse", "--verify", "--quiet", "HEAD") or "").strip()
    state = load(file) or {"start": {"head": head, "files": {}}}
    # Before the checks and before the list of changes: whatever others change from now on counts as new the next time
    now = snapshot(root)
    changed = changed_since(root, state["start"])
    if not changed:
        if state.get("failed"):  # corrected by undoing the change, so no check runs that could show it
            note(root, session, "stop", "", "undone", 0, [])
            save(file, {"start": now})
        return {}
    if state.get("seen") == changed:  # nothing to do again
        return {"systemMessage": f"Shift left: failed at the last check, not run again because no file changed since: {state['failed']}"
                } if state.get("failed") else {}
    # "again": the quick checks, now for everything that was changed, also with the shell
    checks = {"again": config.get("edit", []), "stop": config.get("stop", [])}
    failed, unknown = run_all(root, checks, list(changed), limit("Stop", config), session)
    attempts = state.get("attempts", 0) + 1 if data.get("stop_hook_active") else 1
    summary = "; ".join(text.splitlines()[0] for text in failed)
    save(file, {"start": state["start"], "seen": changed, "failed": summary, "attempts": attempts} if failed or unknown else {"start": now})
    if failed and attempts > MAX_ATTEMPTS:
        unknown.append(f"Still failing after {MAX_ATTEMPTS} attempts: {summary}")
        failed = []
    answer = {"systemMessage": "Shift left: " + " ".join(unknown)} if unknown else {}
    if failed:
        listed = ", ".join(list(changed)[:15]) + (f" and {len(changed) - 15} more" if len(changed) > 15 else "")
        answer |= {"decision": "block", "reason": "\n\n".join([
            f"Checks fail after changes in this session ({listed}).", *failed,
            ("Fix the cause without weakening a test or a rule. If the cause is not one of your changes (others may be working "
             "here at the same time) or needs a decision by the user, change nothing and say so in your answer.")])}
    return answer


def handle(data: dict) -> dict:
    event, session = data.get("hook_event_name"), data.get("session_id", "")
    tool = data.get("tool_input") or {}
    where = Path(data.get("cwd") or PROJECT)
    if event in ("PreToolUse", "PostToolUse"):
        edited = tool.get("file_path") or tool.get("notebook_path")
        if not edited:
            return {}
        where = Path(os.path.abspath(where / edited))
        root = find_root(where.parent)
    else:
        root = find_root(where) or find_root(PROJECT)  # the shell may have left the project
    if not root or not (root / CONFIG).exists():
        return {}
    try:
        config = json.loads((root / CONFIG).read_text(encoding="utf-8"))
    except ValueError as error:
        return {"systemMessage": f"Shift left: {CONFIG} cannot be read, nothing is checked: {error}"}
    name = "" if event in ("SessionStart", "Stop") else (where.parent.resolve() / where.name).relative_to(root).as_posix()
    if event == "PreToolUse" and (denied := before_edit(root, where, name, config, session)):
        return denied
    if event in ("SessionStart", "PreToolUse"):  # in a worktree, the first edit is the start
        file = state_file(root, session)
        if not file.exists():  # it does after compacting or resuming
            save(file, {"start": snapshot(root)})
        return {}
    return at_stop(root, data, config) if event == "Stop" else after_edit(root, name, config, session)


def main() -> dict:
    # A crash must not look like a passed check, and exit code 1 is easily overlooked
    try:
        return handle(json.load(sys.stdin.buffer))  # always UTF-8, unlike sys.stdin on Windows
    except Exception as error:  # noqa: BLE001
        return {"systemMessage": f"Shift left: the hook failed, nothing was checked: {type(error).__name__}: {error}"}


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))  # so that running checks are ended as well
    if answer := main():
        print(json.dumps(answer))
