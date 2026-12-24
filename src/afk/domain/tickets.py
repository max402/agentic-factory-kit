"""What a ticket is made of."""

from dataclasses import dataclass, field
from enum import IntEnum, StrEnum

from afk.domain.lifecycle import State


class Kind(StrEnum):
    FEATURE = "feature"
    BUG = "bug"
    EPIC = "epic"  # groups other tickets, is never built itself


class Priority(IntEnum):
    """Smaller goes first. P0 is for infrastructure only: what other tickets need as proof."""

    P0 = 0
    P1 = 1
    P2 = 2
    P3 = 3


class Size(IntEnum):
    XS = 1
    S = 2
    M = 3
    L = 4


class Lane(StrEnum):
    FAST = "fast"
    STANDARD = "standard"
    CAREFUL = "careful"


class Method(StrEnum):
    """How a criterion is proven."""

    CI = "ci"  # a named test case, or a whole CI job by its name
    DIFF = "diff"  # the change itself shows it
    RUNS = "runs"  # the run history of the pull request
    QA = "qa"  # a QA profile of the project
    AFTER_MERGE = "after_merge"  # checked on the merge commit, never holds up the merge


@dataclass(frozen=True)
class Proof:
    method: Method
    # ci: test case or job. qa: profile. after_merge: "run <event>", test case or job.
    name: str = ""


@dataclass(frozen=True)
class Criterion:
    id: str
    text: str
    proof: Proof | None = None


@dataclass(frozen=True)
class Detail:
    """A part of the ticket that no field holds, as it was written."""

    title: str
    text: str


@dataclass(frozen=True)
class Ticket:
    number: int
    title: str
    kind: Kind = Kind.FEATURE
    state: State = State.IDEA
    story: str = ""
    tasks: tuple[str, ...] = ()
    criteria: tuple[Criterion, ...] = ()
    out_of_scope: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    details: tuple[Detail, ...] = ()
    waiting: str = ""  # why it cannot go on, whatever its state
    blocked_by: frozenset[int] = field(default_factory=frozenset)
    part_of: int | None = None  # an epic
    discovered_from: int | None = None  # the ticket whose work brought it up
    lane: Lane = Lane.STANDARD
    size: Size | None = None
    level: int | None = None  # what an agent must be able to handle, 1 to 3
    infrastructure: bool = False  # CI and test tooling
    priority: Priority = Priority.P1
    order: int | None = None  # within one priority
