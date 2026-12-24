import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from afk.board.form import FormError, from_data, to_data
from afk.board.store import MIGRATIONS, Board, BoardError, Link, Mirror
from afk.domain.lifecycle import NotAllowedError, State
from afk.domain.tickets import (
    Criterion,
    Detail,
    Kind,
    Lane,
    Method,
    Priority,
    Proof,
    Size,
    Ticket,
)

FULL = Ticket(
    number=1,
    title="Show the price",
    kind=Kind.BUG,
    state=State.SHAPING,
    story="A buyer wants to see the price before paying.",
    tasks=("Read it", "Show it"),
    criteria=(
        Criterion("AC1", "The page shows 5 EUR.", Proof(Method.CI, "PriceTest.shows")),
        Criterion("AC2", "The text is right."),
    ),
    out_of_scope=("Discounts",),
    files=("src/price.py",),
    open_questions=("Which currency?",),
    details=(Detail("Context", "Part of the shop."),),
    waiting="for the owner",
    lane=Lane.CAREFUL,
    size=Size.M,
    level=2,
    infrastructure=True,
    priority=Priority.P0,
    order=5,
)
READY = Ticket(
    number=0,
    title="Show the price",
    state=State.SHAPING,
    story="A buyer wants to see the price before paying.",
    criteria=(Criterion("AC1", "The page shows 5 EUR.", Proof(Method.CI, "PriceTest.shows")),),
    out_of_scope=("Discounts",),
    size=Size.S,
    level=1,
)


@pytest.fixture
def board(tmp_path: Path) -> Iterator[Board]:
    with Board.open(tmp_path / "board.db") as board:
        yield board


def new(board: Board, title: str = "Something", kind: Kind = Kind.FEATURE) -> int:
    return board.add(Ticket(0, title, kind), "owner")


def test_a_ticket_comes_back_as_it_was(board: Board) -> None:
    assert board.add(FULL, "owner", "wanted") == 1
    assert board.ticket(1) == FULL
    [event] = board.events(1)
    assert (event.who, event.what, event.why) == ("owner", "created", "wanted")


@given(
    st.builds(
        Ticket,
        number=st.just(1),
        title=st.text(min_size=1),
        details=st.lists(st.builds(Detail, st.text(), st.text())).map(tuple),
        criteria=st.lists(st.builds(Criterion, st.text(), st.text())).map(tuple),
    )
)
def test_plain_data_loses_nothing(ticket: Ticket) -> None:
    assert Ticket(**from_data(to_data(ticket))) == ticket  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "data",
    [
        {"colour": "red"},
        {"title": 5},
        {"priority": "P9"},
        {"tasks": "one"},
        {"level": True},
        {"infrastructure": 1},
        {"criteria": [{"id": "AC1"}]},
        {"criteria": [{"id": "AC1", "text": "x", "prof": None}]},
    ],
)
def test_data_that_does_not_fit_is_refused(data: dict[str, object]) -> None:
    with pytest.raises(FormError):
        from_data(data)


def test_an_edit_records_old_and_new(board: Board) -> None:
    n = new(board)
    assert board.edit(n, {"priority": Priority.P2, "title": "Something"}, "owner") == ["priority"]
    assert board.events(n)[-1].detail == {"priority": ["P1", "P2"]}
    assert board.edit(n, {"priority": Priority.P2}, "owner") == []
    assert len(board.events(n)) == 2


def test_an_edit_of_an_old_version_is_refused(board: Board) -> None:
    n = new(board)
    seen = board.version(n)
    board.edit(n, {"title": "Other"}, "analyst", version=seen)
    with pytest.raises(BoardError, match="has changed"):
        board.edit(n, {"title": "Mine"}, "owner", version=seen)
    assert board.ticket(n).title == "Other"


@pytest.mark.parametrize("name", ["state", "number", "blocked_by", "part_of"])
def test_an_edit_cannot_go_around_the_rules(board: Board, name: str) -> None:
    n = new(board)
    with pytest.raises(BoardError, match="cannot be edited"):
        board.edit(n, {name: None}, "owner")


def test_a_ticket_needs_a_title(board: Board) -> None:
    with pytest.raises(BoardError, match="title"):
        new(board, " ")
    n = new(board)
    with pytest.raises(BoardError, match="title"):
        board.edit(n, {"title": ""}, "owner")


def test_states_follow_the_table(board: Board) -> None:
    n = new(board)
    with pytest.raises(NotAllowedError):
        board.move(n, State.BUILDING, "owner")
    board.move(n, State.SHAPING, "analyst", "worth it")
    assert board.ticket(n).state is State.SHAPING
    assert board.events(n)[-1].detail == {"state": ["idea", "shaping"]}


def test_only_a_ready_ticket_becomes_ready_and_stays_it(board: Board) -> None:
    n = new(board)
    board.move(n, State.SHAPING, "analyst")
    with pytest.raises(BoardError, match="the goal is missing"):
        board.move(n, State.READY, "analyst")
    n = board.add(READY, "analyst")
    board.move(n, State.READY, "analyst")
    with pytest.raises(BoardError, match="acceptance criteria"):
        board.edit(n, {"criteria": ()}, "analyst")
    board.edit(n, {"priority": Priority.P2}, "analyst")


def test_links(board: Board) -> None:
    a, b, c = new(board), new(board), new(board, kind=Kind.EPIC)
    assert board.link(a, Link.BLOCKED_BY, b, "owner")
    assert not board.link(a, Link.BLOCKED_BY, b, "owner")
    board.link(a, Link.PART_OF, c, "owner")
    board.link(a, Link.DISCOVERED_FROM, b, "owner")
    got = board.ticket(a)
    assert (got.blocked_by, got.part_of, got.discovered_from) == (frozenset({b}), c, b)
    assert board.unlink(a, Link.BLOCKED_BY, b, "owner")
    assert not board.unlink(a, Link.BLOCKED_BY, b, "owner")
    assert board.ticket(a).blocked_by == frozenset()


def test_links_that_cannot_work_are_refused(board: Board) -> None:
    a, b, c = new(board), new(board), new(board)
    epic, inner = new(board, kind=Kind.EPIC), new(board, kind=Kind.EPIC)
    board.link(a, Link.BLOCKED_BY, b, "owner")
    board.link(b, Link.BLOCKED_BY, c, "owner")
    board.link(inner, Link.PART_OF, epic, "owner")
    for number, kind, other, says in [
        (c, Link.BLOCKED_BY, a, "waits for"),
        (a, Link.BLOCKED_BY, a, "itself"),
        (a, Link.PART_OF, b, "no epic"),
        (epic, Link.PART_OF, inner, "part of"),
        (inner, Link.PART_OF, epic + 9, "no ticket"),
        (a, Link.BLOCKED_BY, 99, "no ticket"),
    ]:
        with pytest.raises(BoardError, match=says):
            board.link(number, kind, other, "owner")
    board.link(a, Link.PART_OF, epic, "owner")
    with pytest.raises(BoardError, match="already"):
        board.link(a, Link.PART_OF, inner, "owner")


def test_a_failed_change_leaves_nothing_behind(board: Board) -> None:
    with pytest.raises(BoardError):
        board.add(Ticket(0, "New", blocked_by=frozenset({99})), "owner")
    assert board.tickets() == {}

    def two_changes() -> None:
        with board.write():
            new(board)
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        two_changes()
    assert board.tickets() == {}


def test_events_cannot_be_changed_or_deleted(board: Board, tmp_path: Path) -> None:
    new(board)
    db = sqlite3.connect(tmp_path / "board.db")
    for statement in ("UPDATE event SET who = 'x'", "DELETE FROM event"):
        with pytest.raises(sqlite3.IntegrityError, match="never"):
            db.execute(statement)
    db.close()


def test_the_mirror_remembers_one_issue_for_each_ticket(board: Board) -> None:
    n = new(board)
    board.agree(Mirror(n, 7, "a", "b"))
    board.agree(Mirror(n, 7, "c", "d"))
    assert board.mirrors() == {n: Mirror(n, 7, "c", "d")}


def test_one_backup_a_day_that_can_be_opened(tmp_path: Path) -> None:
    path, backups = tmp_path / "board.db", tmp_path / "backups"
    today = datetime(2026, 1, 1, tzinfo=UTC)
    for day in range(40):
        for _ in range(2):
            with Board.open(path, backups, lambda day=day: today + timedelta(day)) as board:  # type: ignore[misc]
                new(board)
    kept = sorted(backups.iterdir())
    assert len(kept) == 30
    assert kept[-1].name == "2026-02-09-v5.db"
    with Board.open(kept[-1]) as board:
        assert len(board.tickets()) == 78


def test_a_file_from_a_newer_afk_is_left_alone(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "board.db")
    db.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
    db.close()
    with pytest.raises(BoardError, match="newer"), Board.open(tmp_path / "board.db"):
        pass


WRITER = """
import sys
from pathlib import Path
from afk.board.store import Board
from afk.domain.tickets import Ticket
for _ in range(20):
    with Board.open(Path(sys.argv[1])) as board:
        board.add(Ticket(0, "Something"), "script")
"""


def test_processes_that_write_at_once_do_not_disturb_each_other(tmp_path: Path) -> None:
    path = tmp_path / "board.db"
    running = [subprocess.Popen([sys.executable, "-c", WRITER, str(path)]) for _ in range(4)]
    assert [p.wait(timeout=60) for p in running] == [0] * 4
    with Board.open(path) as board:
        assert list(board.tickets()) == list(range(1, 81))


def test_decisions_of_an_older_board_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "board.db"
    monkeypatch.setattr("afk.board.store.MIGRATIONS", MIGRATIONS[:2])
    with Board.open(path) as board:
        board._db.execute(  # noqa: SLF001  written the way the older afk did
            "INSERT INTO decision VALUES (1, NULL, '', 'accepted', 'Q?', '[]', 'a', '', '', '', '')"
        )
    monkeypatch.undo()
    with Board.open(path) as board:
        assert [(d.question, d.matters) for d in board.decisions()] == [("Q?", False)]


def test_the_last_brief_counts(board: Board) -> None:
    assert board.brief() == ""
    board.put_brief("A shop.\n", "owner")
    board.put_brief("A shop for books.", "owner")
    assert board.brief() == "A shop for books."
    for wrong in (" ", "x" * 6001):
        with pytest.raises(BoardError, match="the brief"):
            board.put_brief(wrong, "owner")
