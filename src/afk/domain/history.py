"""What happened to a ticket, and what follows from it for the next step.

The history is a list of events, oldest first. Every result names the commit it belongs to: an
approval or a QA result for another commit does not count.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from afk.domain.review import COUNTED, Cause, Verdict


class Ci(StrEnum):
    NONE = "none"  # the project has no CI for this change
    PENDING = "pending"
    GREEN = "green"
    FAILED = "failed"
    ENVIRONMENT = "environment"  # the CI system itself failed, not the change


class Senior(StrEnum):
    AVAILABLE = "available"
    RUNNING = "running"
    SUBMITTED = "submitted"
    UNABLE = "unable"


SENIOR_MOVES: dict[Senior, frozenset[Senior]] = {
    Senior.AVAILABLE: frozenset({Senior.RUNNING}),
    # Back to available: an account limit or a moved branch ended the run, the attempt is not spent.
    Senior.RUNNING: frozenset({Senior.SUBMITTED, Senior.UNABLE, Senior.AVAILABLE}),
    Senior.SUBMITTED: frozenset(),
    Senior.UNABLE: frozenset(),
}


class QaResult(StrEnum):
    PASS = "pass"  # noqa: S105  not a password
    FAIL = "fail"
    MISSING = "missing"  # it ran and proved nothing
    ENVIRONMENT = "environment"
    UNSUPPORTED = "unsupported"  # this machine cannot run the profile


@dataclass(frozen=True)
class Worked:
    """The Dev finished a build or a repair. No commit: nothing was pushed."""

    commit: str = ""


@dataclass(frozen=True)
class BranchMoved:
    """A rebase, or a commit from somebody else. `same_change`: the change itself is identical."""

    commit: str
    same_change: bool


@dataclass(frozen=True)
class BaseConflict:
    """The base branch does not fit any more. Somebody has to bring the two together."""


@dataclass(frozen=True)
class SeniorMoved:
    to: Senior
    commit: str = ""


@dataclass(frozen=True)
class Reviewed:
    """A finished review. An approval covers the small fixes that the reviewer pushed itself."""

    verdict: Verdict
    commit: str
    polished: str = ""  # the commit with those fixes
    ci: Ci = Ci.NONE
    causes: tuple[Cause, ...] = ()


@dataclass(frozen=True)
class ArchitectReviewed:
    approved: bool
    commit: str


@dataclass(frozen=True)
class QaRan:
    profile: str
    result: QaResult
    commit: str
    passed: int = 0
    failed: int = 0
    of_product: bool = True  # False: the run only showed that the machine is able to do it
    cleaned_up: bool = True

    @property
    def proves(self) -> bool:
        """A clean exit alone is no proof, and neither is a run without a single test."""
        return (
            self.result is QaResult.PASS
            and self.of_product
            and self.cleaned_up
            and self.passed > 0
            and self.failed == 0
        )


class Grant(StrEnum):
    GO_ON = "go_on"  # the question is answered, the counters stay
    FRESH_BUDGET = "fresh_budget"  # the review counters start again, with a review
    SEND_BACK = "send_back"  # the same, but a repair comes first
    ACCEPT = "accept"  # good enough as it is on this commit; only the owner may say so
    ALLOW = "allow"  # go on with the step that cannot be undone, for this commit; owner only


OWNER_ONLY = frozenset({Grant.ACCEPT, Grant.ALLOW})


@dataclass(frozen=True)
class OwnerAnswered:
    grant: Grant


@dataclass(frozen=True)
class AfkDecided:
    """afk's own way out of a dead end. It has one for each ticket."""

    grant: Grant

    def __post_init__(self) -> None:
        if self.grant in OWNER_ONLY:
            raise ValueError(f"only the owner can answer {self.grant}")


type Event = (
    Worked
    | BranchMoved
    | BaseConflict
    | SeniorMoved
    | Reviewed
    | ArchitectReviewed
    | QaRan
    | OwnerAnswered
    | AfkDecided
)


@dataclass(frozen=True)
class Record:
    """What the history adds up to for the newest commit."""

    commit: str = ""
    passes: int = 0
    requests: int = 0
    repairs: int = 0
    repairs_before_review: int = 0
    empty_builds: int = 0  # builds in a row that pushed nothing
    repair_owed: bool = False
    # Repairs that use up none of the limits: the owner wants one, or the base branch conflicts.
    sent_back: bool = False
    conflict: bool = False
    fruitless_merges: int = 0  # repairs in a row that did not settle the conflict
    verdict: Verdict | None = None  # of the last counted pass
    hold: Reviewed | None = None  # a review since then that used up no pass
    approved: bool = False
    accepted: bool = False
    allowed: bool = False  # the owner agreed to what cannot be undone, for this commit
    decided: bool = False  # afk has used its own decision
    architect_approved: bool | None = None  # None: did not look at this commit
    senior: Senior = Senior.AVAILABLE
    causes: tuple[Cause, ...] = ()
    qa: dict[str, QaRan] = field(default_factory=dict)  # the newest run of each profile
    fruitless_qa: dict[str, int] = field(default_factory=dict)  # runs without any result


def add_up(history: Sequence[Event]) -> Record:
    record = Record()
    for event in history:
        record = _add(record, event)
    return record


def _add(r: Record, event: Event) -> Record:  # noqa: C901  one case for each event
    match event:
        case Worked():
            return _worked(r, event)
        case BranchMoved():
            moved = _new_commit(r, event.commit)
            if event.same_change:  # the approvals stay; CI and QA have to run again
                return replace(
                    moved,
                    approved=r.approved,
                    accepted=r.accepted,
                    architect_approved=r.architect_approved,
                )
            return moved
        case BaseConflict():
            return replace(r, conflict=True)
        case SeniorMoved():
            if event.to not in SENIOR_MOVES[r.senior]:
                raise ValueError(f"the senior attempt cannot go from {r.senior} to {event.to}")
            return replace(_new_commit(r, event.commit), senior=event.to)
        case Reviewed():
            return _reviewed(r, event)
        case ArchitectReviewed():
            if event.commit != r.commit:
                return r
            return replace(r, architect_approved=event.approved)
        case QaRan():
            return _qa_ran(r, event)
        case OwnerAnswered():
            return _answered(r, event.grant)
        case AfkDecided():
            return replace(_answered(r, event.grant), decided=True)


def _new_commit(r: Record, commit: str) -> Record:
    if not commit or commit == r.commit:
        return r
    r = replace(r, conflict=False, fruitless_merges=0)
    waited = r.hold is not None and r.hold.verdict is Verdict.EVIDENCE_HOLD
    return replace(
        r,
        commit=commit,
        hold=None if waited else r.hold,
        approved=False,
        accepted=False,
        allowed=False,
        architect_approved=None,
        qa={},
        fruitless_qa={},
    )


def _worked(r: Record, event: Worked) -> Record:
    after = replace(_new_commit(r, event.commit), repair_owed=False, sent_back=False)
    if after.architect_approved is False:  # answered in words, so the architect looks again
        after = replace(after, architect_approved=None)
    if not r.commit:
        return replace(after, empty_builds=0 if event.commit else r.empty_builds + 1)
    if r.conflict and not event.commit:
        return replace(after, fruitless_merges=r.fruitless_merges + 1)
    if r.sent_back or r.conflict:
        return after
    if r.passes:
        return replace(after, repairs=r.repairs + 1)
    return replace(after, repairs_before_review=r.repairs_before_review + 1)


def _reviewed(r: Record, event: Reviewed) -> Record:
    on_newest = event.commit == r.commit
    if on_newest:
        r = _new_commit(r, event.polished)
    r = replace(r, causes=event.causes or r.causes)
    if event.verdict not in COUNTED:
        return replace(r, hold=event)
    asks = event.verdict is Verdict.CHANGES_REQUESTED
    return replace(
        r,
        passes=r.passes + 1,
        requests=r.requests + asks,
        repair_owed=asks,
        verdict=event.verdict,
        hold=None,
        approved=on_newest and event.verdict is Verdict.APPROVED,
    )


def _qa_ran(r: Record, event: QaRan) -> Record:
    if event.commit != r.commit:
        return r
    fruitless = dict(r.fruitless_qa)
    if event.result is QaResult.MISSING or (event.result is QaResult.PASS and not event.proves):
        fruitless[event.profile] = fruitless.get(event.profile, 0) + 1
    # New evidence is what an evidence hold was waiting for.
    waited = r.hold is not None and r.hold.verdict is Verdict.EVIDENCE_HOLD
    return replace(
        r,
        qa=r.qa | {event.profile: event},
        fruitless_qa=fruitless,
        hold=None if waited else r.hold,
    )


def _answered(r: Record, grant: Grant) -> Record:
    # An answer is new input, so a hold ends and a fruitless attempt may be tried again.
    held = r.hold if r.hold and r.hold.verdict is Verdict.AWAITING_SENIOR else None
    r = replace(r, hold=held, empty_builds=0, fruitless_qa={}, sent_back=False)
    r = replace(r, fruitless_merges=0)
    if grant is Grant.ALLOW:
        return replace(r, allowed=True)
    if grant is Grant.ACCEPT:
        return replace(r, accepted=True)
    if grant in (Grant.FRESH_BUDGET, Grant.SEND_BACK):
        return replace(
            r,
            passes=0,
            requests=0,
            repairs=0,
            repairs_before_review=0,
            repair_owed=False,
            verdict=None,
            hold=None,
            approved=False,
            architect_approved=None,
            sent_back=grant is Grant.SEND_BACK and bool(r.commit),
        )
    return r
