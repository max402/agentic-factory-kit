"""Takes in new code of afk by itself, once it is merged and its tests have passed.

Who may merge a change to afk is not decided here: this only follows the base branch.
"""

import json
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from afk.machine.slots import slot
from afk.workspace.code import OwnCode

EVERY = 300.0  # seconds between two looks
ON_TRIAL = 3600.0  # so long a breakdown is blamed on the new code


def starts(folder: Path) -> str:
    """Why the code there does not even start. Empty: it does."""
    done = subprocess.run(
        [sys.executable, "-c", "import afk.cli.main"],
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        cwd=folder,
        timeout=60,
    )
    return done.stderr.strip()[-500:] if done.returncode else ""


@dataclass
class Updates:
    code: OwnCode
    tested: Callable[[str], bool]  # CI has passed for this commit
    state: Path  # shared by all loops of this machine, because they share the code
    say: Callable[[str], None] = print
    starts: Callable[[Path], str] = starts
    clock: Callable[[], float] = time.time
    _runs: str = field(init=False)  # the commit that this process has loaded
    _next: float = 0
    _look: Future[str] | None = None
    _said: str = ""

    def __post_init__(self) -> None:
        self._runs = self.code.head()

    def wants_restart(self, pool: ThreadPoolExecutor | None = None) -> bool:
        """Asked again and again. Looks every few minutes, beside the work."""
        if self._look is None:
            if self.clock() < self._next:
                return False
            self._next = self.clock() + EVERY
            self._look = pool.submit(self.look) if pool else _at_once(self.look)
        if not self._look.done():
            return False
        look, self._look = self._look, None
        said = str(look.exception() or look.result())
        if said and said != self._said:
            self.say(f"afk's own code: {said}")
        self._said = said
        # Another loop may have brought it up to date, or the owner.
        if look.exception() or self.code.head() == self._runs or self.code.why_not():
            return False
        return not self.starts(self.code.folder)

    def look(self) -> str:
        """Brings the checkout up to date if that is safe. Says what happened."""
        if why := self.code.why_not():
            return f"stays as it is, {why}"
        with slot(self.state, "update", 1) as mine:
            if not mine or not (new := self.code.newer()) or new in self._bad():
                return ""
            if not self.tested(new):
                return f"{new[:10]} waits until its tests have passed"
            old = self.code.head()
            self.code.take(new)
            if why := self.starts(self.code.folder):
                self._reject(new, old)
                return f"{new[:10]} does not start, so the old one stays: {why}"
            self._note({"old": old, "new": new, "at": self.clock()})
            return f"{new[:10]} is merged and tested, afk starts again with it"

    def broke_down(self) -> bool:
        """The loop has ended with an error. True: it was new code, and the old one is back."""
        if self._runs in self._bad() and self.code.head() != self._runs:
            return True  # another loop has gone back already
        trial = self._read().get("trial")
        if not isinstance(trial, dict) or trial["new"] != self._runs:
            return False
        if self.clock() - trial["at"] > ON_TRIAL or self.code.why_not():
            return False
        self._reject(trial["new"], trial["old"])
        self.say(f"afk's own code: {trial['new'][:10]} broke down, back to {trial['old'][:10]}")
        return True

    def _reject(self, new: str, old: str) -> None:
        self.code.go_back(old)
        self._write({"bad": [*self._bad(), new][-20:]})

    def _bad(self) -> list[str]:
        found = self._read().get("bad")
        return found if isinstance(found, list) else []

    def _note(self, trial: dict[str, object]) -> None:
        self._write({"bad": self._bad(), "trial": trial})

    def _read(self) -> dict[str, object]:
        try:
            found = json.loads((self.state / "update.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def _write(self, what: dict[str, object]) -> None:
        self.state.mkdir(parents=True, exist_ok=True)
        new = self.state / "update.json.new"
        new.write_text(json.dumps(what), encoding="utf-8")
        new.replace(self.state / "update.json")


def _at_once(work: Callable[[], str]) -> Future[str]:
    future: Future[str] = Future()
    try:
        future.set_result(work())
    except Exception as error:  # noqa: BLE001  the same way as in a thread
        future.set_exception(error)
    return future
