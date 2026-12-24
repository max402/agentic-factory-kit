"""What to do when the checks of the base branch itself fail."""

from dataclasses import dataclass
from enum import StrEnum

from afk.domain.history import Ci
from afk.domain.lifecycle import UNBLOCKS, State

MOST_BUGS = 3  # for one time that it is red


@dataclass(frozen=True)
class BaseCi:
    """The newest runs on the base branch. Pending: a newer run than the red one is not over."""

    ci: Ci
    commit: str = ""
    output: str = ""


class Next(StrEnum):
    NOTHING = "nothing"
    BUG = "bug"  # a new ticket repairs it
    LAST_BUG = "last_bug"  # the repairs do not help, so the owner has to look at it
    GREEN = "green"  # it is over


def next_for_base(ci: Ci, bugs: int, newest: State | None, *, repair_was_in: bool) -> Next:
    """`bugs`: the tickets since it became red, `newest` the state of the last of them.

    A bug that the owner drops means that merges go on although it is red.
    """
    if ci is Ci.GREEN and bugs:
        return Next.GREEN
    if ci is not Ci.FAILED:
        return Next.NOTHING
    if newest is None:
        return Next.BUG
    if newest not in {State.DONE, State.VERIFYING} or not repair_was_in:
        return Next.NOTHING
    return Next.BUG if bugs < MOST_BUGS else Next.LAST_BUG


def holds_merges(newest: State | None) -> bool:
    return newest is not None and newest not in UNBLOCKS
