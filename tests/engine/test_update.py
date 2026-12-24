"""afk follows its own base branch: tested code only, never over changes, and back when it fails."""

import signal
from collections.abc import Callable
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.engine.service import Switches, serve
from afk.engine.update import EVERY, ON_TRIAL, Updates
from afk.forge.app import NotFoundError, ci_passed
from afk.workspace.code import OwnCode
from tests.engine.test_loop import Outside, loop_for, luck_of
from tests.workspace.test_git import git, practice


class Own:
    """The code of afk, somebody who merges, and a loop that runs the code."""

    def __init__(self, folder: Path) -> None:
        self.here = practice(folder).main
        self.other = folder / "other"
        git(folder, "clone", "-q", str(folder / "origin.git"), str(self.other))
        self.now, self.passed, self.broken = 1000.0, True, ""
        self.said: list[str] = []
        self.state = folder / "own"
        self.updates = self.loop()

    def loop(self) -> Updates:
        return Updates(
            OwnCode(self.here), lambda _: self.passed, self.state, self.said.append,
            lambda _: self.broken, lambda: self.now,
        )  # fmt: skip

    def merge(self) -> str:
        (self.other / "new.txt").write_text(f"{self.now}\n", encoding="utf-8")
        git(self.other, "add", ".")
        git(self.other, "commit", "-qm", "A fix")
        git(self.other, "push", "-q", "origin", "HEAD:main")
        return git(self.other, "rev-parse", "HEAD")

    def head(self) -> str:
        return git(self.here, "rev-parse", "HEAD")

    def later(self, seconds: float = EVERY) -> None:
        self.now += seconds


@pytest.fixture
def own(tmp_path: Path) -> Own:
    return Own(tmp_path)


def test_new_code_is_taken_once_it_is_tested(own: Own) -> None:
    assert not own.updates.wants_restart()  # nothing is new
    own.passed, new = False, own.merge()
    assert not own.updates.wants_restart()  # it looks only every few minutes
    own.later()
    assert not own.updates.wants_restart()
    assert own.head() != new
    assert "waits until its tests have passed" in own.said[-1]
    own.passed = True
    own.later()
    other = own.loop()  # of another project, with the same code
    assert own.updates.wants_restart()
    assert own.head() == new
    assert other.wants_restart()
    assert not own.loop().wants_restart()  # the new process has the new code


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda here: git(here, "checkout", "-qb", "mine"), "is on the branch mine"),
        (lambda here: (here / "a.txt").write_text("x"), "not committed"),
    ],
)
def test_a_checkout_that_is_in_use_is_left_alone(
    own: Own, change: Callable[[Path], object], why: str
) -> None:
    change(own.here)
    before, _ = own.head(), own.merge()
    assert not own.updates.wants_restart()
    assert own.head() == before
    assert why in own.said[0]
    own.later()
    own.updates.wants_restart()
    assert len(own.said) == 1  # said once


def test_own_commits_are_never_lost(own: Own) -> None:
    git(own.here, "commit", "-q", "--allow-empty", "-m", "Mine")
    own.updates = own.loop()
    before, _ = own.head(), own.merge()
    assert not own.updates.wants_restart()
    assert own.head() == before


def test_code_that_does_not_start_is_taken_back_and_not_tried_again(own: Own) -> None:
    before, _ = own.head(), own.merge()
    own.broken = "SyntaxError"
    assert not own.updates.wants_restart()
    assert own.head() == before
    assert "does not start" in own.said[-1]
    own.broken = ""
    own.later()
    assert not own.updates.wants_restart()
    own.later()
    fixed = own.merge()
    assert own.updates.wants_restart()
    assert own.head() == fixed


def test_a_breakdown_soon_after_goes_back(own: Own) -> None:
    before, _ = own.head(), own.merge()
    assert own.updates.wants_restart()
    new, other = own.loop(), own.loop()
    assert new.broke_down()
    assert own.head() == before
    assert other.broke_down()
    assert not own.loop().broke_down()  # the old code is not blamed


def test_a_breakdown_much_later_has_another_cause(own: Own) -> None:
    new = own.merge()
    assert own.updates.wants_restart()
    updates = own.loop()
    own.later(ON_TRIAL + 1)
    assert not updates.broke_down()
    assert own.head() == new


@pytest.mark.parametrize("breaks", [False, True])
def test_the_loop_starts_again_by_itself(own: Own, tmp_path: Path, *, breaks: bool) -> None:
    before, _ = own.head(), own.merge()
    if breaks:
        assert own.updates.wants_restart()
        own.updates = own.loop()
    again: list[str] = []
    handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1)}
    with Board.open(tmp_path / "b.db") as board:
        loop = loop_for(board, Outside(luck_of(1)), tmp_path)

        def broken(**_: object) -> bool:
            raise KeyError("a fault in the new code")

        if breaks:
            loop.round = broken  # type: ignore[method-assign]
        try:
            assert serve(
                loop,
                Switches(tmp_path / "state"),
                again=lambda: again.append(own.head()),
                updates=own.updates,
            )
        finally:
            for sign, handler in handlers.items():
                signal.signal(sign, handler)
    assert len(again) == 1
    assert (again[0] == before) == breaks


def test_tests_have_passed_only_when_all_have_ended_well() -> None:
    def runs(*ends: tuple[int, str | None]) -> Callable[..., object]:
        found = [
            {"id": n, "workflow_id": flow, "conclusion": end} for n, (flow, end) in enumerate(ends)
        ]
        return lambda *_: {"workflow_runs": found}

    def passed(*ends: tuple[int, str | None]) -> bool:
        return ci_passed(None, "someone/afk", "abc", runs(*ends))

    assert passed((1, "success"), (2, "success"))
    assert passed((1, "failure"), (1, "success"))  # started once more
    assert not passed()
    assert not passed((1, "success"), (2, None))
    assert not passed((1, "success"), (2, "failure"))
    assert not passed((1, "cancelled"))

    def nobody(*_: object) -> object:
        raise NotFoundError("404")

    with pytest.raises(NotFoundError):
        ci_passed(None, "someone/afk", "abc", nobody)
