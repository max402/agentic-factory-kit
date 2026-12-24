"""How far a milestone is and when it will probably be done.

A milestone is an epic that is not part of another one. Only the tickets at the ends count, not the
epics between them.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from afk.domain.lifecycle import FINISHED, State
from afk.domain.tickets import Kind, Ticket

LEAST = 3  # finished tickets, before a date is worth something
WINDOW = 14 * 86400.0  # seconds that the speed is taken from
SHORTEST = 86400.0  # a good first hour says nothing about the weeks after it


@dataclass(frozen=True)
class Progress:
    number: int
    title: str
    done: int
    total: int
    expected: float | None  # seconds since 1970; None: too early to say, or nothing moves


def milestones(
    tickets: Mapping[int, Ticket], done_at: Mapping[int, float], now: float
) -> list[Progress]:
    """The open ones. `done_at`: when each finished ticket was finished."""
    parts: dict[int, list[int]] = {}
    for n, t in tickets.items():
        if t.part_of is not None:
            parts.setdefault(t.part_of, []).append(n)
    return [
        _progress(t, _ends(n, tickets, parts), tickets, done_at, now)
        for n, t in tickets.items()
        if t.kind is Kind.EPIC and t.part_of is None and t.state not in FINISHED
    ]


def _ends(epic: int, tickets: Mapping[int, Ticket], parts: Mapping[int, list[int]]) -> list[Ticket]:
    found, todo, seen = [], [epic], set[int]()
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        todo += parts.get(n, [])
        if tickets[n].kind is not Kind.EPIC:
            found.append(tickets[n])
    return [t for t in found if t.state not in {State.CANCELLED, State.DUPLICATE}]


def _progress(
    epic: Ticket,
    ends: list[Ticket],
    tickets: Mapping[int, Ticket],
    done_at: Mapping[int, float],
    now: float,
) -> Progress:
    done = [t.number for t in ends if t.state is State.DONE]
    left = len(ends) - len(done)
    # Its own speed, so that other work that goes first is in it already.
    lately = sorted(done_at[n] for n in done if n in done_at and done_at[n] > now - WINDOW)
    expected = None
    if left and len(lately) >= LEAST:
        expected = now + left * max(now - lately[0], SHORTEST) / len(lately)
    return Progress(epic.number, tickets[epic.number].title, len(done), len(ends), expected)
