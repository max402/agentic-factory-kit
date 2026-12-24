"""Three lanes: how much care a ticket gets, and the script that moves it up."""

from collections.abc import Collection
from dataclasses import dataclass
from fnmatch import fnmatchcase

from afk.domain.tickets import Lane

FAST_MAX_FILES = 3
FAST_MAX_LINES = 80


@dataclass(frozen=True)
class LaneRules:
    architect_reviews: bool | None  # None: the project's configuration decides
    senior_attempt: bool  # after the review limit; without it the owner decides
    may_merge_alone: bool  # and does, unless the project's configuration turns it off


LANES: dict[Lane, LaneRules] = {
    # A fast ticket that needs more than one repair or the senior first becomes a standard one,
    # see `planner`.
    Lane.FAST: LaneRules(architect_reviews=False, senior_attempt=True, may_merge_alone=True),
    Lane.STANDARD: LaneRules(architect_reviews=None, senior_attempt=True, may_merge_alone=True),
    Lane.CAREFUL: LaneRules(architect_reviews=True, senior_attempt=False, may_merge_alone=False),
}

# The default of the project setting `auto_merge`. An empty one leaves every merge to the owner.
AUTO_MERGE = frozenset(lane for lane, rules in LANES.items() if rules.may_merge_alone)


def lane_for_change(
    lane: Lane, files: Collection[str], changed_lines: int, sensitive: Collection[str] = ()
) -> tuple[Lane, str]:
    """The lane after a look at the real change, and why it is another one ("" when it is not).

    A ticket only moves up. `sensitive` has the project's path patterns; `*` also matches `/`.
    """
    if lane is not Lane.CAREFUL:
        hit = next((f for f in sorted(files) if any(fnmatchcase(f, p) for p in sensitive)), None)
        if hit is not None:
            return Lane.CAREFUL, f"{hit} is a sensitive path"
    if lane is Lane.FAST and len(files) > FAST_MAX_FILES:
        return Lane.STANDARD, f"{len(files)} files changed, the fast lane allows {FAST_MAX_FILES}"
    if lane is Lane.FAST and changed_lines > FAST_MAX_LINES:
        return (
            Lane.STANDARD,
            f"{changed_lines} lines changed, the fast lane allows {FAST_MAX_LINES}",
        )
    return lane, ""
