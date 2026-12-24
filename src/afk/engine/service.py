"""Keeps the loop going, one for each project, until it is told to stop."""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Event

from afk.engine.loop import Loop
from afk.machine.processes import end_left_over
from afk.machine.slots import slot

THREADS = 64  # threads that wait cost nothing; plans, slots and heavy places set the limit
TICK = 1.0


class Switches:
    """How other processes see and steer the loop: files in the state folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.paused = folder / "paused"
        self.pid = folder / "loop.pid"

    def running(self) -> int:
        """The process of the loop, 0 if there is none."""
        with slot(self.folder, "loop", 1) as free:
            if free:
                return 0
        try:
            return int(self.pid.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0

    def pause(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.paused.touch()

    def resume(self) -> None:
        self.paused.unlink(missing_ok=True)

    def stop(self) -> bool:
        if pid := self.running():
            os.kill(pid, signal.SIGTERM)
        return bool(pid)


def serve(loop: Loop, switches: Switches, *, until_done: bool = False) -> bool:
    """False: another process has the loop already."""
    end = Event()
    with slot(switches.folder, "loop", 1) as free:
        if not free:
            return False
        switches.pid.write_text(str(os.getpid()), encoding="utf-8")
        for sign in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sign, lambda *_: end.set())
        loop.pool = ThreadPoolExecutor(THREADS)
        with _awake():
            try:
                loop.recover()
                _go_on(loop, switches, end.is_set, until_done=until_done)
            finally:
                _leave(loop)
                loop.pool.shutdown()
                switches.pid.unlink(missing_ok=True)
    return True


@contextmanager
def _awake() -> Iterator[None]:
    """The Mac does not go to sleep as long as the loop runs."""
    if sys.platform != "darwin":
        yield
        return
    keep = ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]
    with subprocess.Popen(keep, stdin=subprocess.DEVNULL, start_new_session=True) as process:
        try:
            yield
        finally:
            process.terminate()


def _go_on(loop: Loop, switches: Switches, ended: Callable[[], bool], *, until_done: bool) -> None:
    while not ended():
        happened = loop.round(start=not switches.paused.exists())
        if happened:
            continue
        if until_done and not loop.running and not loop.board.steps():
            return
        if loop.running:
            wait(loop.running.values(), timeout=TICK, return_when=FIRST_COMPLETED)
        else:
            time.sleep(TICK)


def _leave(loop: Loop) -> None:
    """Ends what runs. The steps stay open on the board, so the next start repeats them."""
    for future in loop.running.values():
        future.cancel()
    steps = loop.board.steps()
    while open_ones := [n for n, f in loop.running.items() if not f.done()]:
        for number in open_ones:
            if number in steps and steps[number].logs:
                with suppress(OSError):
                    end_left_over(Path(steps[number].logs))
        wait([loop.running[n] for n in open_ones], timeout=TICK)
