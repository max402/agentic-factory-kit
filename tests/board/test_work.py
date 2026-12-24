from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from afk.board import store
from afk.board.store import Board, Decision, OpenStep
from afk.domain.history import (
    AfkDecided,
    ArchitectReviewed,
    BaseConflict,
    BranchMoved,
    Ci,
    Event,
    Grant,
    OwnerAnswered,
    QaRan,
    QaResult,
    Reviewed,
    Senior,
    SeniorMoved,
    Worked,
)
from afk.domain.review import Cause, Disposition, Verdict
from afk.domain.tickets import Ticket

EVENTS: list[Event] = [
    Worked("h1"),
    BranchMoved("h2", same_change=True),
    BaseConflict(),
    SeniorMoved(Senior.RUNNING),
    Reviewed(
        Verdict.CHANGES_REQUESTED,
        "h2",
        "h3",
        Ci.GREEN,
        (Cause("C1", Disposition.OPEN, True, "C0"),),
    ),
    ArchitectReviewed(True, "h3"),
    QaRan("smoke", QaResult.PASS, "h3", 4),
    OwnerAnswered(Grant.ALLOW),
    AfkDecided(Grant.SEND_BACK),
]


def test_a_history_comes_back_as_it_was(tmp_path: Path) -> None:
    with Board.open(tmp_path / "b.db") as board:
        number = board.add(Ticket(0, "A"), "me")
        for event in EVENTS:
            board.happened(number, "me", event, "because", run={"tokens": 3})
        assert board.history(number) == EVENTS


def test_open_steps(tmp_path: Path) -> None:
    with Board.open(tmp_path / "b.db") as board:
        number = board.add(Ticket(0, "A"), "me")
        board.put_step(OpenStep(number, "build", "logs"))
        waits = OpenStep(number, "build", "", 2, 99.5, "no room")
        board.put_step(waits)
        assert board.steps() == {number: waits}
        board.end_step(number)
        assert board.steps() == {}


def test_decisions_are_numbered_and_can_be_changed(tmp_path: Path) -> None:
    now = datetime(2026, 12, 24, tzinfo=UTC)
    with Board.open(tmp_path / "b.db", now=lambda: now) as board:
        first = Decision("How long?", "90 days", "short list", options=("90 days", "a year"))
        assert [board.put_decision(first), board.put_decision(first)] == [1, 2]
        got = board.decisions()[1]
        assert (got.number, got.at, got.options) == (2, now.isoformat(), first.options)

        board.put_decision(replace(got, state="changed", chosen="a year", words="longer"))
        assert [d.chosen for d in board.decisions()] == ["90 days", "a year"]


def test_an_older_board_gets_the_new_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    monkeypatch.setattr(store, "MIGRATIONS", store.MIGRATIONS[:1])
    with Board.open(tmp_path / "b.db") as board:
        board.add(Ticket(0, "A"), "me")
    monkeypatch.undo()
    with Board.open(tmp_path / "b.db", tmp_path / "backups") as board:
        assert board.ticket(1).title == "A"
        assert board.steps() == {}
    assert list((tmp_path / "backups").glob("*-v1.db"))
