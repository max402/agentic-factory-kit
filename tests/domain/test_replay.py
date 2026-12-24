"""Whole tickets, step by step: the step the planner must choose, then what came of it.

The patterns come from comparing the planner with finished real tickets. The tickets here are made
up: only the order of events is realistic.
"""

import pytest

from afk.domain.history import (
    ArchitectReviewed,
    BranchMoved,
    Ci,
    Event,
    Grant,
    OwnerAnswered,
    Reviewed,
    Senior,
    SeniorMoved,
    Worked,
    add_up,
)
from afk.domain.lifecycle import State
from afk.domain.planner import Action, Situation, next_step
from afk.domain.review import Verdict
from afk.domain.tickets import Lane

# The state of CI, the step to choose, and the events that follow it.
Scene = tuple[Ci, Action, tuple[Event, ...]]

BUILD: Scene = (Ci.NONE, Action.BUILD, (Worked("h1"),))


def review(verdict: Verdict, commit: str, polished: str = "", ci: Ci = Ci.GREEN) -> Scene:
    return ci, Action.REVIEW, (Reviewed(verdict, commit, polished, ci),)


def repair(commit: str, ci: Ci = Ci.GREEN) -> Scene:
    return ci, Action.REPAIR, (Worked(commit),)


def architect(commit: str, *, approved: bool) -> Scene:
    return Ci.GREEN, Action.ARCHITECT_REVIEW, (ArchitectReviewed(approved, commit),)


def owner(grant: Grant, ci: Ci = Ci.GREEN) -> Scene:
    return ci, Action.ASK_OWNER, (OwnerAnswered(grant),)


MERGE: Scene = (Ci.GREEN, Action.MERGE, ())

TICKETS: dict[str, tuple[Lane, list[Scene]]] = {
    "polished by the reviewer and merged": (
        Lane.STANDARD,
        [
            BUILD,
            (Ci.PENDING, Action.WAIT, ()),
            review(Verdict.APPROVED, "h1", polished="h2"),
            (Ci.PENDING, Action.WAIT, ()),
            architect("h2", approved=True),
            MERGE,
        ],
    ),
    "CI is red on the reviewer's own edit": (
        Lane.STANDARD,
        [
            BUILD,
            review(Verdict.APPROVED, "h1", polished="h2"),
            review(Verdict.CHANGES_REQUESTED, "h2", ci=Ci.FAILED),
            repair("h3", ci=Ci.FAILED),
            review(Verdict.APPROVED, "h3"),
            architect("h3", approved=True),
            MERGE,
        ],
    ),
    "the branch moves right after the request, and the repair starts at once": (
        Lane.STANDARD,
        [
            BUILD,
            (
                Ci.GREEN,
                Action.REVIEW,
                (Reviewed(Verdict.CHANGES_REQUESTED, "h1"), BranchMoved("m1", same_change=True)),
            ),
            repair("h2", ci=Ci.PENDING),
            review(Verdict.APPROVED, "h2"),
            architect("h2", approved=True),
            MERGE,
        ],
    ),
    "two requests, then the third pass hands over to the senior": (
        Lane.STANDARD,
        [
            BUILD,
            review(Verdict.CHANGES_REQUESTED, "h1"),
            repair("h2"),
            review(Verdict.CHANGES_REQUESTED, "h2"),
            repair("h3"),
            review(Verdict.AWAITING_SENIOR, "h3"),
            (
                Ci.GREEN,
                Action.SENIOR_ATTEMPT,
                (SeniorMoved(Senior.RUNNING), SeniorMoved(Senior.SUBMITTED, "s1")),
            ),
            review(Verdict.APPROVED, "s1"),
            architect("s1", approved=True),
            MERGE,
        ],
    ),
    "the architect objects after the last pass, and the owner gives a fresh budget": (
        Lane.CAREFUL,
        [
            BUILD,
            review(Verdict.CHANGES_REQUESTED, "h1"),
            repair("h2"),
            review(Verdict.CHANGES_REQUESTED, "h2"),
            repair("h3"),
            review(Verdict.APPROVED, "h3"),
            architect("h3", approved=False),
            owner(Grant.FRESH_BUDGET),
            review(Verdict.CHANGES_REQUESTED, "h3"),
            repair("h4"),
            review(Verdict.APPROVED, "h4"),
            architect("h4", approved=True),
            owner(Grant.ACCEPT),
            MERGE,
        ],
    ),
    "the review cannot find a proof, and the owner sends the ticket back": (
        Lane.STANDARD,
        [
            BUILD,
            review(Verdict.EVIDENCE_HOLD, "h1"),
            owner(Grant.SEND_BACK),
            repair("h2"),
            review(Verdict.APPROVED, "h2"),
            architect("h2", approved=True),
            MERGE,
        ],
    ),
    "no machine for a CI job: neither a review nor a repair is spent on it": (
        Lane.STANDARD,
        [
            BUILD,
            (Ci.ENVIRONMENT, Action.WAIT, ()),
            (Ci.PENDING, Action.WAIT, ()),
            review(Verdict.APPROVED, "h1"),
            architect("h1", approved=True),
            MERGE,
        ],
    ),
}


@pytest.mark.parametrize("name", TICKETS)
def test_a_whole_ticket(name: str) -> None:
    lane, scenes = TICKETS[name]
    history: list[Event] = []
    for number, (ci, action, events) in enumerate(scenes, 1):
        record = add_up(history)
        state = State.CHECKING if record.commit else State.READY
        got = next_step(Situation(state, lane, record, ci))
        assert got.action is action, f"step {number}: {got.reason}"
        history += events
