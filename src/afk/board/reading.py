"""The board for those who only look at it."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from afk.board.store import MIGRATIONS, Board, BoardError


@contextmanager
def read_only(path: Path) -> Iterator[Board]:
    """One moment of the board. SQLite itself refuses every change, and nothing is created."""
    with closing(_connect(path)) as db:
        version = int(db.execute("PRAGMA user_version").fetchone()[0])
        if version != len(MIGRATIONS):
            age = "a newer" if version > len(MIGRATIONS) else "an older"
            raise BoardError(f"{path} was written by {age} afk")
        db.execute("BEGIN")  # so that all that is read belongs together
        yield Board(db)


class Changes:
    """Says whether somebody has written to the board since the last question."""

    def __init__(self, path: Path) -> None:
        self._db = _connect(path)
        self._seen = self._version()

    def _version(self) -> int:
        return int(self._db.execute("PRAGMA data_version").fetchone()[0])

    def any(self) -> bool:
        before, self._seen = self._seen, self._version()
        return self._seen != before

    def close(self) -> None:
        self._db.close()


def _connect(path: Path) -> sqlite3.Connection:
    try:
        db = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30, isolation_level=None
        )
        db.execute("PRAGMA query_only = ON")
    except sqlite3.OperationalError as error:
        raise BoardError(f"the board {path} cannot be read: {error}") from None
    return db
