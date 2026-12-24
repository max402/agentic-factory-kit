"""Programs that afk starts: each in a group of its own, so that all of it can be ended."""

import os
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

FILE = "process"  # in the folder of a run


def remember(pid: int, logs: Path) -> None:
    """For the case that afk dies and the program goes on."""
    (logs / FILE).write_text(f"{pid}\n{_born(pid)}", encoding="utf-8")


def end_left_over(logs: Path) -> bool:
    """Ends what an afk that died has left running. False: nothing was."""
    try:
        pid, born = (logs / FILE).read_text(encoding="utf-8").split("\n", 1)
    except (OSError, ValueError):
        return False
    # The number may belong to another program by now.
    if not born or _born(int(pid)) != born:
        return False
    for how in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(int(pid), how)
        except (ProcessLookupError, PermissionError):
            break
        for _ in range(20):
            if _born(int(pid)) != born:
                return True
            time.sleep(0.1)
    return True


def _born(pid: int) -> str:
    try:
        done = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],  # noqa: S607
            check=False,
            capture_output=True,
            text=True,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )
    except FileNotFoundError:  # a very small Linux; then nothing can be told apart
        return ""
    return done.stdout.strip()


def end_group(process: subprocess.Popen[bytes]) -> None:
    """Ends a program and everything it started and left behind."""
    for how in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, how)
        except (ProcessLookupError, PermissionError):  # macOS says the second for a dead group
            break
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            continue
        time.sleep(0.2)
    process.wait()


def run_logged(
    command: Sequence[str], folder: Path, env: Mapping[str, str], logs: Path, seconds: float
) -> int | None:
    """Its exit code, None if it took too long. What it printed is added to `output.log`."""
    with (
        (logs / "output.log").open("ab") as out,
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            env=dict(env),
            cwd=folder,
            start_new_session=True,
        ) as process,
    ):
        remember(process.pid, logs)
        try:
            return process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            return None
        finally:
            end_group(process)
