"""Slots of this machine, counted across all afk processes.

A slot is a locked file. The system unlocks it when its process ends, however it ends, so a crash
never leaves a slot taken.
"""

import fcntl
import os
import subprocess
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

NO_LIMIT = -1
INSIDE = "AFK_HEAVY"  # set for a heavy job, so that one inside another does not wait for it


@contextmanager
def slot(folder: Path, name: str, count: int, *, wait: float | None = None) -> Iterator[bool]:
    """Holds one of `count` slots, 0 meaning no limit. Gives False when none is free.

    `wait`: look again after so many seconds until there is one.
    """
    with slot_file(folder, name, count, wait=wait) as held:
        yield held is not None


@contextmanager
def slot_file(
    folder: Path, name: str, count: int, *, wait: float | None = None
) -> Iterator[int | None]:
    """The same, but gives the open file. A program that inherits it holds the slot as well.

    None: no slot is free. NO_LIMIT: there is no file.
    """
    if not count:
        yield NO_LIMIT
        return
    folder.mkdir(parents=True, exist_ok=True)
    while (held := _take(folder, name, count)) is None and wait is not None:
        time.sleep(wait)
    try:
        yield held
    finally:
        if held is not None:
            os.close(held)


def _take(folder: Path, name: str, count: int) -> int | None:
    for n in range(count):
        file = os.open(folder / f"{name}.{n}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(file)
        else:
            return file
    return None


def run_heavy(command: Sequence[str], folder: Path, count: int, env: Mapping[str, str]) -> int:
    """Runs a build or a full test when a slot is free. Returns its exit code."""
    if env.get(INSIDE):
        return subprocess.run(command, check=False, env=env).returncode
    with slot(folder, "heavy", count, wait=1.0):
        # The child does not inherit the lock, so a daemon it leaves behind holds no slot.
        return subprocess.run(command, check=False, env={**env, INSIDE: "1"}).returncode
