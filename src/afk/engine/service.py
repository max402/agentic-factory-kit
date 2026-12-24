"""Keeps the loop going, one for each project, until it is told to stop."""

import os
import signal
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Event

from afk.engine.loop import Loop
from afk.engine.update import Updates
from afk.machine.processes import end_left_over
from afk.machine.slots import slot

THREADS = 64  # threads that wait cost nothing; plans, slots and heavy places set the limit
TICK = 1.0
AGAIN = signal.SIGUSR1
PATIENCE = 60.0  # seconds that a restart waits for what is short, such as a merge


def start_again() -> None:
    """The same process with the code that is on the disk now. Its programs stay its children."""
    os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])  # noqa: S606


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

    def restart(self) -> float | None:
        """Asks the loop to start again with the code as it is now. Gives the time of its start."""
        if not (pid := self.running()):
            return None
        before = self.started()
        os.kill(pid, AGAIN)
        return before

    def started(self) -> float:
        try:
            return self.pid.stat().st_mtime
        except OSError:
            return 0.0

    def stop(self) -> bool:
        if pid := self.running():
            os.kill(pid, signal.SIGTERM)
        return bool(pid)


def serve(
    loop: Loop,
    switches: Switches,
    *,
    until_done: bool = False,
    again: Callable[[], None] = start_again,
    updates: Updates | None = None,
) -> bool:
    """False: another process has the loop already."""
    end, restart = Event(), Event()
    with slot(switches.folder, "loop", 1) as free:
        if not free:
            return False
        switches.pid.write_text(str(os.getpid()), encoding="utf-8")
        for sign in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sign, lambda *_: end.set())
        signal.signal(AGAIN, lambda *_: restart.set())
        loop.pool = ThreadPoolExecutor(THREADS)
        with _awake():
            try:
                loop.recover()

                def over() -> bool:
                    if updates and updates.wants_restart(loop.pool):
                        restart.set()
                    return end.is_set() or restart.is_set()

                _go_on(loop, switches, over, until_done=until_done)
                if restart.is_set() and not end.is_set():
                    _hand_over(loop)
            except Exception:
                if not (updates and updates.broke_down()):
                    raise
                traceback.print_exc()
                restart.set()
            finally:
                if end.is_set() or not restart.is_set():
                    _leave(loop)
                    loop.pool.shutdown()
                    switches.pid.unlink(missing_ok=True)
        if restart.is_set() and not end.is_set():
            again()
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


def _hand_over(loop: Loop) -> None:
    """Lets agents run on, ends other long programs, and waits for what is over in a moment."""
    loop.health.end()
    for future in loop.running.values():
        future.cancel()
    end = time.monotonic() + PATIENCE
    while time.monotonic() < end:
        steps, open_ones = loop.board.steps(), []
        for number, future in loop.running.items():
            step = steps.get(number)
            if future.done() or (step and loop.can_go_on(step)):
                continue
            open_ones.append(future)
            if step and step.logs:
                with suppress(OSError):
                    end_left_over(Path(step.logs))
        if not open_ones:
            return
        wait(open_ones, timeout=TICK)


def _leave(loop: Loop) -> None:
    """Ends what runs. The steps stay open on the board, so the next start repeats them."""
    loop.health.end()
    for future in loop.running.values():
        future.cancel()
    steps = loop.board.steps()
    while open_ones := [n for n, f in loop.running.items() if not f.done()]:
        for number in open_ones:
            if number in steps and steps[number].logs:
                with suppress(OSError):
                    end_left_over(Path(steps[number].logs))
        wait([loop.running[n] for n in open_ones], timeout=TICK)
