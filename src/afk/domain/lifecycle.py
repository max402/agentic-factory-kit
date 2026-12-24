"""The path of a ticket: one table, used by everything that moves or shows tickets."""

from dataclasses import dataclass
from enum import StrEnum


class State(StrEnum):
    IDEA = "idea"
    SHAPING = "shaping"
    READY = "ready"
    BUILDING = "building"
    CHECKING = "checking"
    REVIEWING = "reviewing"
    REPAIRING = "repairing"
    MERGING = "merging"
    VERIFYING = "verifying"
    DONE = "done"
    PARKED = "parked"
    CANCELLED = "cancelled"
    DUPLICATE = "duplicate"


# Without an event of afk's own these belong to somebody else: a pull request was there before.
ELSEWHERE = {State.CHECKING, State.REVIEWING, State.REPAIRING, State.MERGING, State.VERIFYING}


class Role(StrEnum):
    ANALYST = "analyst"
    ARCHITECT = "architect"
    DEV = "dev"
    SENIOR_DEV = "senior_dev"
    REVIEWER = "reviewer"
    QA = "qa"
    SCRIPT = "script"  # afk itself, no model
    OWNER = "owner"


@dataclass(frozen=True)
class Rule:
    meaning: str
    actor: Role | None  # who acts next; None: nobody, the ticket rests
    leads_to: frozenset[State]


_EXITS = {State.PARKED, State.CANCELLED, State.DUPLICATE}


def _rule(meaning: str, actor: Role | None, *leads_to: State) -> Rule:
    return Rule(meaning, actor, frozenset(leads_to))


RULES: dict[State, Rule] = {
    State.IDEA: _rule("A raw wish, bug report or finding", Role.ANALYST, State.SHAPING, *_EXITS),
    State.SHAPING: _rule(
        "Gets its story, criteria, proofs, size and lane", Role.ANALYST, State.READY, *_EXITS
    ),
    State.READY: _rule(
        "Can start as soon as its dependencies are done",
        Role.DEV,
        State.BUILDING,
        State.SHAPING,
        *_EXITS,
    ),
    State.BUILDING: _rule("Code is written", Role.DEV, State.CHECKING, State.READY, *_EXITS),
    State.CHECKING: _rule(
        "CI and QA profiles run on the newest commit",
        Role.SCRIPT,
        State.REVIEWING,
        State.REPAIRING,
        State.MERGING,
        *_EXITS,
    ),
    State.REVIEWING: _rule(
        "The change is compared with the ticket",
        Role.REVIEWER,
        State.CHECKING,
        State.REPAIRING,
        State.MERGING,
        *_EXITS,
    ),
    State.REPAIRING: _rule("Findings or a red check are fixed", Role.DEV, State.CHECKING, *_EXITS),
    State.MERGING: _rule(
        "Rebase, last check, merge",
        Role.SCRIPT,
        State.VERIFYING,
        State.CHECKING,
        State.REVIEWING,
        State.REPAIRING,
        *_EXITS,
    ),
    State.VERIFYING: _rule('Criteria marked "after merge" are proven', Role.SCRIPT, State.DONE),
    State.DONE: _rule("Finished", None),
    # A parked ticket goes back to where it was.
    State.PARKED: _rule(
        "Left alone until the owner takes it up again",
        Role.OWNER,
        State.IDEA,
        State.SHAPING,
        State.READY,
        State.BUILDING,
        State.CHECKING,
        State.REVIEWING,
        State.REPAIRING,
        State.MERGING,
        State.CANCELLED,
        State.DUPLICATE,
    ),
    State.CANCELLED: _rule("Will not be done", None),
    State.DUPLICATE: _rule("Another ticket covers it", None),
}

FINISHED = frozenset({State.DONE, State.CANCELLED, State.DUPLICATE})
# Tickets that wait for one of these can start: its change is merged, or it will never come.
UNBLOCKS = FINISHED | {State.VERIFYING}


class NotAllowedError(ValueError):
    """A ticket was asked to go where the table does not lead."""


def allowed(now: State, to: State) -> bool:
    return to in RULES[now].leads_to


def move(now: State, to: State) -> State:
    """Every change of state goes through here."""
    if not allowed(now, to):
        raise NotAllowedError(f"a ticket cannot go from {now} to {to}")
    return to


def after_work(now: State, *, new_commit: bool) -> State:
    """Where a ticket goes when a step that may write code has ended.

    A new commit is always checked first. A first build without one starts again from `ready`. A
    repair without one may have answered the findings in words, so it is looked at again.
    """
    if now is State.REPAIRING or (new_commit and now is not State.CHECKING):
        return move(now, State.CHECKING)
    return move(now, State.READY) if now is State.BUILDING else now
