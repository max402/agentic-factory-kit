import sqlite3
from pathlib import Path

import pytest

from afk.board.reading import Changes, read_only
from afk.board.store import MIGRATIONS, Board, BoardError
from afk.domain.tickets import Ticket


@pytest.fixture
def path(tmp_path: Path) -> Path:
    path = tmp_path / "board.db"
    with Board.open(path) as board:
        board.add(Ticket(0, "One"), "owner")
    return path


def test_it_reads_and_cannot_write(path: Path) -> None:
    with read_only(path) as board:
        assert board.ticket(1).title == "One"
        with pytest.raises(sqlite3.OperationalError):
            board.note(1, "owner", "seen")
        with pytest.raises(sqlite3.OperationalError):
            board.set_mark("reported", 1)


def test_what_is_read_belongs_to_one_moment(path: Path) -> None:
    with read_only(path) as board:
        assert len(board.tickets()) == 1
        with Board.open(path) as other:
            other.add(Ticket(0, "Two"), "owner")
        assert len(board.tickets()) == 1
    with read_only(path) as board:
        assert len(board.tickets()) == 2


def test_a_missing_board_is_not_created(tmp_path: Path) -> None:
    with pytest.raises(BoardError, match="cannot be read"), read_only(tmp_path / "no" / "x.db"):
        pass
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("step", "age"), [(1, "a newer"), (-1, "an older")])
def test_a_board_of_another_version_is_refused(path: Path, step: int, age: str) -> None:
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version = {len(MIGRATIONS) + step}")
    db.close()
    with pytest.raises(BoardError, match=age), read_only(path):
        pass


def test_changes_of_others_are_noticed_once(path: Path) -> None:
    changes = Changes(path)
    assert not changes.any()
    with Board.open(path) as board:
        board.note(1, "owner", "seen")
    assert changes.any()
    assert not changes.any()
    changes.close()
