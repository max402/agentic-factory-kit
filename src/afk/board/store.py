"""The board: one SQLite file with all tickets of a project.

Every change writes its event in the same transaction. States change only through `move`, which
follows the table in `domain.lifecycle`, and through `place`, with which the import puts a ticket
where it stands on GitHub.
"""

import json
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from afk.board.form import FIXED, LINKS, from_data, to_data
from afk.board.history import event_from_data, event_to_data
from afk.domain.history import Event
from afk.domain.lifecycle import FINISHED, State, move
from afk.domain.priority import waits_for
from afk.domain.proofs import required_profiles
from afk.domain.readiness import Builder, readiness_problems
from afk.domain.tickets import Kind, Size, Ticket

# One entry per version of the file. An entry never changes once it was released.
MIGRATIONS = [
    """
    CREATE TABLE ticket (
        number INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        state TEXT NOT NULL,
        waiting TEXT NOT NULL,
        lane TEXT NOT NULL,
        size TEXT,
        level INTEGER,
        infrastructure INTEGER NOT NULL,
        priority TEXT NOT NULL,
        "order" INTEGER,
        body TEXT NOT NULL,    -- the longer fields, as JSON
        version INTEGER NOT NULL
    ) STRICT;
    CREATE TABLE link (        -- "a blocked_by b", "a part_of b", "a discovered_from b"
        ticket INTEGER NOT NULL REFERENCES ticket,
        type TEXT NOT NULL CHECK (type IN ('blocked_by', 'part_of', 'discovered_from')),
        other INTEGER NOT NULL REFERENCES ticket,
        PRIMARY KEY (ticket, type, other)
    ) STRICT;
    CREATE UNIQUE INDEX one_parent ON link (ticket, type) WHERE type <> 'blocked_by';
    CREATE TABLE event (
        id INTEGER PRIMARY KEY,
        ticket INTEGER NOT NULL REFERENCES ticket,
        at TEXT NOT NULL,
        who TEXT NOT NULL,
        what TEXT NOT NULL,
        why TEXT NOT NULL,
        detail TEXT NOT NULL   -- JSON; for a change: field -> [old, new]
    ) STRICT;
    CREATE INDEX event_ticket ON event (ticket, id);
    CREATE TRIGGER event_stays BEFORE UPDATE ON event
        BEGIN SELECT RAISE(ABORT, 'events never change'); END;
    CREATE TRIGGER event_kept BEFORE DELETE ON event
        BEGIN SELECT RAISE(ABORT, 'events are never deleted'); END;
    CREATE TABLE mirror (
        ticket INTEGER PRIMARY KEY REFERENCES ticket,
        issue INTEGER NOT NULL UNIQUE,
        sent TEXT NOT NULL,    -- hash of what the board last agreed on with GitHub
        seen TEXT NOT NULL     -- hash of the issue as it was then
    ) STRICT;
    """,
    """
    CREATE TABLE step (        -- the work on a ticket that has not ended, one for each ticket
        ticket INTEGER PRIMARY KEY REFERENCES ticket,
        action TEXT NOT NULL,
        logs TEXT NOT NULL,    -- the folder of the run; empty: nothing runs, it waits
        tries INTEGER NOT NULL,
        not_before REAL NOT NULL,
        why TEXT NOT NULL
    ) STRICT;
    CREATE TABLE decision (
        number INTEGER PRIMARY KEY,
        ticket INTEGER REFERENCES ticket,
        at TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('accepted', 'changed', 'waiting', 'approved')),
        question TEXT NOT NULL,
        options TEXT NOT NULL, -- JSON
        chosen TEXT NOT NULL,
        why TEXT NOT NULL,
        undo TEXT NOT NULL,    -- how to take it back
        "commit" TEXT NOT NULL, -- an approval counts only for this one
        words TEXT NOT NULL    -- what the owner said
    ) STRICT;
    CREATE TABLE mark (name TEXT PRIMARY KEY, value INTEGER NOT NULL) STRICT;
    """,
    """
    ALTER TABLE decision ADD COLUMN matters INTEGER NOT NULL DEFAULT 0; -- the owner should hear it
    """,
    """
    CREATE TABLE brief (       -- what the product is for; the last one counts
        number INTEGER PRIMARY KEY,
        at TEXT NOT NULL,
        who TEXT NOT NULL,
        text TEXT NOT NULL
    ) STRICT;
    """,
    """
    ALTER TABLE decision ADD COLUMN effects TEXT NOT NULL DEFAULT '[]'; -- of each option, JSON
    ALTER TABLE decision ADD COLUMN lost TEXT NOT NULL DEFAULT '';      -- for good, by a yes
    ALTER TABLE decision ADD COLUMN advice TEXT NOT NULL DEFAULT '';
    CREATE TABLE talk (        -- with the owner
        number INTEGER PRIMARY KEY,
        at TEXT NOT NULL,
        told INTEGER NOT NULL, -- the last event that the owner knows
        minutes REAL,          -- of the owner's time; NULL: nobody said
        state TEXT NOT NULL    -- how the product is doing, in a plain sentence
    ) STRICT;
    """,
]
COLUMNS = (
    "number", "kind", "title", "state", "waiting", "lane", "size", "level", "infrastructure",
    "priority", "order",
)  # fmt: skip
KEPT_BACKUPS = 30
LONGEST_BRIEF = 6000  # characters, because agents get it with their tickets
DECISION = "decision"  # one was made or changed
HISTORY = "history"  # the events that `domain.history` adds up


class BoardError(ValueError):
    pass


class Link(StrEnum):
    BLOCKED_BY = "blocked_by"
    PART_OF = "part_of"
    DISCOVERED_FROM = "discovered_from"


@dataclass(frozen=True)
class Entry:
    """An event as it was written."""

    ticket: int
    at: str
    who: str
    what: str
    why: str
    detail: dict[str, object]
    number: int = 0  # only `noted` fills it


@dataclass(frozen=True)
class OpenStep:
    ticket: int
    action: str
    logs: str = ""  # empty: nothing runs, it waits
    tries: int = 0  # in a row that came to nothing
    not_before: float = 0
    why: str = ""


@dataclass(frozen=True)
class Decision:
    """afk decides and goes on. `waiting`: it cannot be undone, so the owner has to answer."""

    question: str
    chosen: str
    why: str
    ticket: int | None = None
    options: tuple[str, ...] = ()
    undo: str = ""
    state: str = "accepted"  # accepted, changed, waiting, approved
    commit: str = ""
    words: str = ""  # the owner's
    matters: bool = False  # worth the owner's time; the others are only counted in the report
    number: int = 0
    at: str = ""
    effects: tuple[str, ...] = ()  # what each option leads to, in the order of the options
    lost: str = ""  # what a yes would destroy or give away for good
    advice: str = ""


@dataclass(frozen=True)
class Talk:
    at: str
    minutes: float | None
    state: str


@dataclass(frozen=True)
class Mirror:
    ticket: int
    issue: int
    sent: str
    seen: str


def _use_wal(db: sqlite3.Connection) -> None:
    """SQLite does not wait here by itself when two processes create the file at once."""
    for _ in range(100):
        try:
            db.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            time.sleep(0.05)
        else:
            return
    raise BoardError("the board is in use and cannot be opened")


def _now() -> datetime:
    return datetime.now(UTC)


class Board:
    def __init__(self, db: sqlite3.Connection, now: Callable[[], datetime] = _now) -> None:
        self._db = db
        self._now = now
        self._writing = False

    @staticmethod
    @contextmanager
    def open(
        path: Path, backups: Path | None = None, now: Callable[[], datetime] = _now
    ) -> Iterator["Board"]:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=30, isolation_level=None)) as db:
            db.execute("PRAGMA foreign_keys = ON")
            _use_wal(db)
            board = Board(db, now)
            version = board._version()
            if version > len(MIGRATIONS):
                raise BoardError(f"{path} was written by a newer afk")
            if backups and version:
                board._back_up(backups, version)
            board._migrate()
            yield board

    def _version(self) -> int:
        return int(self._db.execute("PRAGMA user_version").fetchone()[0])

    def _migrate(self) -> None:
        if self._version() == len(MIGRATIONS):
            return
        with self.write():
            for number in range(self._version(), len(MIGRATIONS)):
                for statement in _statements(MIGRATIONS[number]):
                    self._db.execute(statement)
                self._db.execute(f"PRAGMA user_version = {number + 1}")

    def _back_up(self, folder: Path, version: int) -> None:
        """One copy a day, and one before the file gets a new version."""
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{self._now():%Y-%m-%d}-v{version}.db"
        if target.exists():
            return
        part = target.with_suffix(".part")
        part.unlink(missing_ok=True)
        with closing(sqlite3.connect(part)) as copy:
            self._db.backup(copy)
        part.replace(target)
        for old in sorted(folder.glob("*.db"))[:-KEPT_BACKUPS]:
            old.unlink()

    @contextmanager
    def write(self) -> Iterator[None]:
        """One transaction. Inside another one it is a part of that one."""
        if self._writing:
            yield
            return
        self._db.execute("BEGIN IMMEDIATE")
        self._writing = True
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        else:
            self._db.execute("COMMIT")
        finally:
            self._writing = False

    # ------------------------------------------------------------------------------ reading

    def tickets(self) -> dict[int, Ticket]:
        return self._load("number = number", "ticket = ticket")

    def _load(self, which: str, whose: str, *numbers: int) -> dict[int, Ticket]:
        links: dict[int, dict[str, object]] = {}
        rows = self._db.execute(f"SELECT ticket, type, other FROM link WHERE {whose}", numbers)  # noqa: S608
        for number, kind, other in rows:
            mine = links.setdefault(number, {})
            if kind == Link.BLOCKED_BY:
                mine[kind] = [*_list(mine.get(kind)), other]
            else:
                mine[kind] = other
        names = ", ".join(f'"{c}"' for c in COLUMNS)
        out = {}
        rows = self._db.execute(
            f"SELECT {names}, body FROM ticket WHERE {which} ORDER BY number",  # noqa: S608
            numbers,
        )
        for *values, body in rows:
            data = dict(zip(COLUMNS, values, strict=True)) | json.loads(body)
            data["infrastructure"] = bool(data["infrastructure"])
            data |= links.get(data["number"], {})
            out[data["number"]] = Ticket(**from_data(data))  # type: ignore[arg-type]
        return out

    def ticket(self, number: int) -> Ticket:
        try:
            return self._load("number = ?", "ticket = ?", number)[number]
        except KeyError:
            raise BoardError(f"there is no ticket {number}") from None

    def version(self, number: int) -> int:
        row = self._db.execute("SELECT version FROM ticket WHERE number = ?", (number,)).fetchone()
        if not row:
            raise BoardError(f"there is no ticket {number}")
        return int(row[0])

    def events(self, number: int) -> list[Entry]:
        rows = self._db.execute(
            "SELECT ticket, at, who, what, why, detail FROM event WHERE ticket = ? ORDER BY id",
            (number,),
        )
        return [
            Entry(ticket, at, who, what, why, json.loads(detail))
            for ticket, at, who, what, why, detail in rows
        ]

    def noted(self, *what: str) -> list[Entry]:
        """All events of these kinds, of whatever ticket, the oldest first."""
        marks = ", ".join("?" * len(what))
        rows = self._db.execute(
            "SELECT ticket, at, who, what, why, detail, id FROM event"  # noqa: S608
            f" WHERE what IN ({marks}) ORDER BY id",
            what,
        )
        return [Entry(t, at, who, w, why, json.loads(d), i) for t, at, who, w, why, d, i in rows]

    def history(self, number: int) -> list[Event]:
        found = (e.detail for e in self.events(number) if e.what == HISTORY)
        return [event_from_data(d["event"]) for d in found if isinstance(d["event"], dict)]

    def steps(self) -> dict[int, OpenStep]:
        rows = self._db.execute("SELECT ticket, action, logs, tries, not_before, why FROM step")
        return {row[0]: OpenStep(*row) for row in rows}

    def mark(self, name: str) -> int:
        row = self._db.execute("SELECT value FROM mark WHERE name = ?", (name,)).fetchone()
        return int(row[0]) if row else 0

    def news(self, after: int) -> tuple[list[Entry], int]:
        """Everything after the event with this id, and the id of the last one."""
        rows = self._db.execute(
            "SELECT id, ticket, at, who, what, why, detail FROM event WHERE id > ? ORDER BY id",
            (after,),
        ).fetchall()
        found = [Entry(t, at, who, what, y, json.loads(d)) for _, t, at, who, what, y, d in rows]
        return found, int(rows[-1][0]) if rows else after

    def decisions(self) -> list[Decision]:
        names = [f.name for f in fields(Decision)]
        columns = ", ".join(f'"{n}"' for n in names)
        rows = self._db.execute(f"SELECT {columns} FROM decision ORDER BY number")  # noqa: S608
        found: list[dict[str, Any]] = [dict(zip(names, row, strict=True)) for row in rows]
        return [
            Decision(
                **{
                    **d,
                    "options": tuple(json.loads(d["options"])),
                    "matters": bool(d["matters"]),
                    "effects": tuple(json.loads(d["effects"])),
                }
            )
            for d in found
        ]

    def talks(self) -> list[Talk]:
        rows = self._db.execute("SELECT at, minutes, state FROM talk ORDER BY number")
        return [Talk(*r) for r in rows]

    def brief(self) -> str:
        row = self._db.execute("SELECT text FROM brief ORDER BY number DESC LIMIT 1").fetchone()
        return str(row[0]) if row else ""

    def changed_by_others(self, who: str) -> set[int]:
        """Tickets that somebody other than `who` has touched."""
        rows = self._db.execute("SELECT DISTINCT ticket FROM event WHERE who <> ?", (who,))
        return {row[0] for row in rows}

    def mirrors(self) -> dict[int, Mirror]:
        rows = self._db.execute("SELECT ticket, issue, sent, seen FROM mirror ORDER BY ticket")
        return {row[0]: Mirror(*row) for row in rows}

    # ------------------------------------------------------------------------------ writing

    def add(self, ticket: Ticket, who: str, why: str = "") -> int:
        """A new ticket. Its number is the next free one, whatever `ticket` says."""
        with self.write():
            if not ticket.title.strip():
                raise BoardError("a ticket needs a title")
            last = self._db.execute("SELECT COALESCE(MAX(number), 0) FROM ticket").fetchone()[0]
            new = replace(
                ticket, number=last + 1, blocked_by=frozenset(), part_of=None, discovered_from=None
            )
            row = _row(new)
            marks = ", ".join("?" * (len(row) + 1))
            names = ", ".join(f'"{c}"' for c in row)
            self._db.execute(
                f"INSERT INTO ticket ({names}, version) VALUES ({marks})",  # noqa: S608
                (*row.values(), 1),
            )
            self.note(new.number, who, "created", why, {"state": new.state.value})
            for kind, other in links_of(ticket):
                self.link(new.number, kind, other, who, why)
            return new.number

    def edit(
        self,
        number: int,
        changes: Mapping[str, object],
        who: str,
        why: str = "",
        *,
        version: int | None = None,
    ) -> list[str]:
        """Changes fields, but no state and no link. Returns the names of those that differ.

        `version`: the one the caller looked at; a ticket that changed since then is left alone.
        """
        if fixed := FIXED & set(changes):
            raise BoardError(f"cannot be edited: {', '.join(sorted(fixed))}")
        with self.write():
            now = self.version(number)
            if version is not None and version != now:
                raise BoardError(f"the ticket has changed: version {now}, not {version}")
            old = self.ticket(number)
            new = replace(old, **changes)  # type: ignore[arg-type]
            if not new.title.strip():
                raise BoardError("a ticket needs a title")
            if new.state is State.READY:
                _refuse_unless_ready(new)
            return self._save(old, new, "edited", who, why)

    def move(self, number: int, to: State, who: str, why: str = "") -> None:
        with self.write():
            old = self.ticket(number)
            new = replace(old, state=move(old.state, to))
            if to is State.READY:
                _refuse_unless_ready(new)
            self._save(old, new, "moved", who, why)

    def make_epic(self, number: int, who: str, why: str) -> None:
        """It ends with its parts, so it has no work of its own any more, wherever it was."""
        with self.write():
            old = self.ticket(number)
            if old.state in FINISHED:
                raise BoardError(f"{number} has ended")
            new = replace(old, kind=Kind.EPIC, state=State.SHAPING, open_questions=())
            self._save(old, new, "edited", who, why)

    def finish_epic(self, number: int, who: str, why: str) -> None:
        """An epic goes through no states of its own; it is done when its parts are."""
        with self.write():
            old, parts = self.ticket(number), self.tickets().values()
            if old.kind is not Kind.EPIC:
                raise BoardError(f"{number} is no epic")
            if still := [
                t.number for t in parts if t.part_of == number and t.state not in FINISHED
            ]:
                raise BoardError(f"parts are open: {', '.join(map(str, still))}")
            self._save(old, replace(old, state=State.DONE), "moved", who, why)

    def place(self, ticket: Ticket, who: str, why: str) -> list[str]:
        """Sets every field, whatever the state was, but no link. For the import only."""
        with self.write():
            old = self.ticket(ticket.number)
            return self._save(old, ticket, "imported again", who, why)

    def link(self, number: int, kind: Link, other: int, who: str, why: str = "") -> bool:
        """False: it was there already."""
        with self.write():
            tickets = self.tickets()
            for n in (number, other):
                if n not in tickets:
                    raise BoardError(f"there is no ticket {n}")
            now = tickets[number]
            if (kind, other) in links_of(now):
                return False
            if number == other:
                raise BoardError("a ticket cannot be linked to itself")
            if kind is Link.PART_OF:
                if tickets[other].kind is not Kind.EPIC:
                    raise BoardError(f"{other} is no epic")
                _refuse_circle(tickets, number, other)
            if kind is Link.BLOCKED_BY and number in {other, *waits_for(tickets, other)}:
                raise BoardError(f"{other} waits for {number} already, so neither could start")
            current = getattr(now, kind) if kind is not Link.BLOCKED_BY else None
            if current is not None:
                raise BoardError(f"{number} is {kind.replace('_', ' ')} {current} already")
            self._db.execute("INSERT INTO link VALUES (?, ?, ?)", (number, kind.value, other))
            self._touch(number)
            self.note(number, who, "linked", why, {kind.value: other})
            return True

    def unlink(self, number: int, kind: Link, other: int, who: str, why: str = "") -> bool:
        with self.write():
            gone = self._db.execute(
                "DELETE FROM link WHERE ticket = ? AND type = ? AND other = ?",
                (number, kind.value, other),
            ).rowcount
            if gone:
                self._touch(number)
                self.note(number, who, "unlinked", why, {kind.value: other})
            return bool(gone)

    def agree(self, mirror: Mirror) -> None:
        """Remembers on what the ticket and its issue agree."""
        with self.write():
            self._db.execute(
                "INSERT INTO mirror VALUES (?, ?, ?, ?) ON CONFLICT (ticket) DO UPDATE"
                " SET issue = excluded.issue, sent = excluded.sent, seen = excluded.seen",
                (mirror.ticket, mirror.issue, mirror.sent, mirror.seen),
            )

    def happened(self, number: int, who: str, event: Event, why: str = "", **more: object) -> None:
        """Something that the next step depends on."""
        self.note(number, who, HISTORY, why, {"event": event_to_data(event), **more})

    def put_step(self, step: OpenStep) -> None:
        with self.write():
            values = (step.ticket, step.action, step.logs, step.tries, step.not_before, step.why)
            self._db.execute("INSERT OR REPLACE INTO step VALUES (?, ?, ?, ?, ?, ?)", values)

    def end_step(self, number: int) -> None:
        with self.write():
            self._db.execute("DELETE FROM step WHERE ticket = ?", (number,))

    def put_decision(self, decision: Decision, who: str = "afk") -> int:
        """A new one gets the next number. One that has a number replaces that one."""
        with self.write():
            last = self._db.execute("SELECT COALESCE(MAX(number), 0) FROM decision").fetchone()[0]
            at = decision.at or self._now().isoformat(timespec="seconds")
            new = replace(decision, number=decision.number or last + 1, at=at)
            row = {f.name: getattr(new, f.name) for f in fields(new)}
            for name in ("options", "effects"):
                row[name] = json.dumps(row[name], ensure_ascii=False)
            columns = ", ".join(f'"{n}"' for n in row)
            marks = ", ".join("?" * len(row))
            self._db.execute(
                f"INSERT OR REPLACE INTO decision ({columns}) VALUES ({marks})",  # noqa: S608
                tuple(row.values()),
            )
            if new.ticket:
                said = {"number": new.number, "state": new.state, "chosen": new.chosen}
                self.note(new.ticket, who, DECISION, new.question, said)
            return new.number

    def put_brief(self, text: str, who: str) -> None:
        """The earlier ones stay in the file."""
        text = text.strip()
        if not text:
            raise BoardError("the brief is empty")
        if len(text) > LONGEST_BRIEF:
            raise BoardError(f"the brief has {len(text)} characters, {LONGEST_BRIEF} at most")
        with self.write():
            at = self._now().isoformat(timespec="seconds")
            self._db.execute("INSERT INTO brief (at, who, text) VALUES (?, ?, ?)", (at, who, text))

    def put_talk(self, told: int, minutes: float | None, state: str) -> None:
        with self.write():
            at = self._now().isoformat(timespec="seconds")
            self._db.execute(
                "INSERT INTO talk (at, told, minutes, state) VALUES (?, ?, ?, ?)",
                (at, told, minutes, state.strip()),
            )

    def set_mark(self, name: str, value: int) -> None:
        with self.write():
            self._db.execute("INSERT OR REPLACE INTO mark VALUES (?, ?)", (name, value))

    def note(self, number: int, who: str, what: str, why: str = "", detail: object = None) -> None:
        with self.write():
            self._db.execute(
                "INSERT INTO event (ticket, at, who, what, why, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    number,
                    self._now().isoformat(timespec="seconds"),
                    who,
                    what,
                    why,
                    json.dumps(detail or {}, ensure_ascii=False),
                ),
            )

    def _touch(self, number: int) -> None:
        self._db.execute("UPDATE ticket SET version = version + 1 WHERE number = ?", (number,))

    def _save(self, old: Ticket, new: Ticket, what: str, who: str, why: str) -> list[str]:
        before, after = to_data(old), to_data(new)
        changed = {
            name: [before[name], after[name]]
            for name in after
            if name not in LINKS and before[name] != after[name]
        }
        if changed:
            row = _row(new)
            sets = ", ".join(f'"{c}" = ?' for c in row)
            self._db.execute(
                f"UPDATE ticket SET {sets}, version = version + 1 WHERE number = ?",  # noqa: S608
                (*row.values(), new.number),
            )
            self.note(new.number, who, what, why, changed)
        return sorted(changed)


def _refuse_unless_ready(ticket: Ticket) -> None:
    if problems := why_not_ready(ticket):
        raise BoardError(f"not ready: {'; '.join(problems)}")


def why_not_ready(ticket: Ticket) -> list[str]:
    """As long as no agent and no QA profile is configured, any that a ticket names will do."""
    known = ticket.level is not None and ticket.size is not None
    builders = [Builder(ticket.level or 0, ticket.size or Size.XS)] if known else []
    return readiness_problems(ticket, builders, required_profiles(ticket.criteria))


def _refuse_circle(tickets: Mapping[int, Ticket], number: int, parent: int) -> None:
    up: int | None = parent
    while up is not None:
        if up == number:
            raise BoardError(f"{parent} is a part of {number} already")
        up = tickets[up].part_of


def links_of(ticket: Ticket) -> list[tuple[Link, int]]:
    out = [(Link.BLOCKED_BY, n) for n in sorted(ticket.blocked_by)]
    if ticket.part_of is not None:
        out.append((Link.PART_OF, ticket.part_of))
    if ticket.discovered_from is not None:
        out.append((Link.DISCOVERED_FROM, ticket.discovered_from))
    return out


def _row(ticket: Ticket) -> dict[str, object]:
    data = to_data(ticket)
    row = {name: data.pop(name) for name in COLUMNS}
    row["infrastructure"] = int(ticket.infrastructure)
    body = {name: value for name, value in data.items() if name not in LINKS}
    return row | {"body": json.dumps(body, ensure_ascii=False)}


def _list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _statements(script: str) -> Iterator[str]:
    """The single statements. `executescript` would end the transaction."""
    statement = ""
    for line in script.splitlines():
        statement += line + "\n"
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""
