from itertools import product

import pytest

from afk.domain.lifecycle import FINISHED, RULES, NotAllowedError, State, after_work, allowed, move

EXITS = {"parked", "cancelled", "duplicate"}
# Written out a second time on purpose: a change of the table has to be made here as well.
ALLOWED = {
    "idea": {"shaping"} | EXITS,
    "shaping": {"ready"} | EXITS,
    "ready": {"building", "shaping"} | EXITS,
    "building": {"checking", "ready"} | EXITS,
    "checking": {"reviewing", "repairing", "merging"} | EXITS,
    "reviewing": {"checking", "repairing", "merging"} | EXITS,
    "repairing": {"checking"} | EXITS,
    "merging": {"verifying", "checking", "reviewing", "repairing"} | EXITS,
    "verifying": {"done"},
    "done": set(),
    "parked": {
        "idea",
        "shaping",
        "ready",
        "building",
        "checking",
        "reviewing",
        "repairing",
        "merging",
        "cancelled",
        "duplicate",
    },
    "cancelled": set(),
    "duplicate": set(),
}


@pytest.mark.parametrize(("now", "to"), list(product(State, State)))
def test_every_pair_of_states_is_allowed_or_refused(now: State, to: State) -> None:
    if to.value in ALLOWED[now.value]:
        assert move(now, to) is to
    else:
        assert not allowed(now, to)
        with pytest.raises(NotAllowedError, match=f"from {now} to {to}"):
            move(now, to)


def test_only_a_finished_ticket_has_nobody_to_act() -> None:
    assert set(RULES) == set(State)
    assert {s for s in State if RULES[s].actor is None} == FINISHED
    assert {s for s in State if not RULES[s].leads_to} == FINISHED


def test_a_merged_ticket_cannot_be_dropped() -> None:
    assert RULES[State.VERIFYING].leads_to == {State.DONE}


@pytest.mark.parametrize(
    ("now", "new_commit", "then"),
    [
        (State.BUILDING, True, State.CHECKING),
        (State.BUILDING, False, State.READY),
        (State.REPAIRING, True, State.CHECKING),
        (State.REPAIRING, False, State.CHECKING),  # it may have answered in words
        (State.REVIEWING, True, State.CHECKING),  # small fixes by the reviewer
        (State.REVIEWING, False, State.REVIEWING),
        (State.MERGING, True, State.CHECKING),  # a rebase
        (State.CHECKING, True, State.CHECKING),
    ],
)
def test_a_new_commit_is_checked_first(now: State, new_commit: bool, then: State) -> None:
    assert after_work(now, new_commit=new_commit) is then
