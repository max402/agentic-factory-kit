"""The next step for one ticket: rules only, no model, no input or output.

Waiting never uses up a review pass, and there is always a next step, somebody to ask, or a wait
with a condition that ends it.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum

from afk.domain.history import Ci, QaResult, Record, Senior
from afk.domain.lanes import AUTO_MERGE, LANES
from afk.domain.lifecycle import FINISHED, Role, State
from afk.domain.review import (
    MAX_PASSES,
    MAX_REPAIRS,
    MAX_REPAIRS_BEFORE_REVIEW,
    MAX_REQUESTS,
    Verdict,
)
from afk.domain.tickets import Lane

MAX_EMPTY_BUILDS = 2
MAX_FRUITLESS_QA = 2


class Action(StrEnum):
    NOTHING = "nothing"
    WAIT = "wait"
    ASK_OWNER = "ask_owner"
    DECIDE = "decide"
    PARK = "park"
    SHAPE = "shape"
    BUILD = "build"
    REPAIR = "repair"
    SENIOR_ATTEMPT = "senior_attempt"
    RUN_QA = "run_qa"
    REVIEW = "review"
    ARCHITECT_REVIEW = "architect_review"
    RAISE_LANE = "raise_lane"
    MERGE = "merge"
    VERIFY = "verify"


# Who does it, and the state the ticket is in meanwhile. None: it stays where it is.
ACTIONS: dict[Action, tuple[Role | None, State | None]] = {
    Action.NOTHING: (None, None),
    Action.WAIT: (None, None),
    Action.ASK_OWNER: (Role.OWNER, None),
    Action.DECIDE: (Role.ANALYST, None),
    Action.PARK: (Role.SCRIPT, State.PARKED),
    Action.SHAPE: (Role.ANALYST, State.SHAPING),
    Action.BUILD: (Role.DEV, State.BUILDING),
    Action.REPAIR: (Role.DEV, State.REPAIRING),
    Action.SENIOR_ATTEMPT: (Role.SENIOR_DEV, State.REPAIRING),
    Action.RUN_QA: (Role.QA, State.CHECKING),
    Action.REVIEW: (Role.REVIEWER, State.REVIEWING),
    Action.ARCHITECT_REVIEW: (Role.ARCHITECT, State.REVIEWING),
    Action.RAISE_LANE: (Role.SCRIPT, None),
    Action.MERGE: (Role.SCRIPT, State.MERGING),
    Action.VERIFY: (Role.SCRIPT, State.VERIFYING),
}


CANNOT_UNDO = "but the merge cannot be undone"


class Waiting(StrEnum):
    """Why a ticket waits. The value says what ends it."""

    DEPENDENCIES = "until the tickets it is blocked by are merged"
    CI = "until CI has a result"
    ENVIRONMENT = "until the next try, after a pause"
    QA_MACHINE = "until a machine can run the QA profile"
    SENIOR = "until the senior attempt ends"
    OWNER = "until the owner answers"


@dataclass(frozen=True)
class Situation:
    """Everything the next step depends on."""

    state: State
    lane: Lane = Lane.STANDARD
    record: Record = field(default_factory=Record)
    ci: Ci = Ci.NONE  # for the newest commit
    qa_profiles: tuple[str, ...] = ()  # required by the ticket
    open_blockers: tuple[int, ...] = ()
    open_question: str = ""
    # What makes the merge impossible to undo, see `undo`. Then the owner decides about it.
    cannot_undo: str = ""
    # From the project's configuration.
    auto_merge: frozenset[Lane] = AUTO_MERGE
    architect_on_standard: bool = True


@dataclass(frozen=True)
class Step:
    action: Action
    reason: str
    waiting: Waiting | None = None
    qa_profile: str = ""

    @property
    def role(self) -> Role | None:
        return ACTIONS[self.action][0]

    @property
    def state(self) -> State | None:
        """Where the ticket has to be for this step. None: it stays where it is."""
        if self.waiting in (Waiting.CI, Waiting.QA_MACHINE, Waiting.ENVIRONMENT):
            return State.CHECKING
        return ACTIONS[self.action][1]


def next_step(s: Situation) -> Step:
    # The first rule with an answer wins, so their order is part of the policy.
    rules: tuple[Callable[[Situation], Step | None], ...] = (
        _outside_the_loop,
        _before_the_build,
        _sent_back,
        _known_repair,
        _ci,
        _accepted,
        _before_the_first_review,
        _qa,
        _holds,
        _after_approval,
        _after_requests,
    )
    for rule in rules:
        step = rule(s)
        if step:
            return _within_the_fast_lane(s, step)
    raise AssertionError(f"no rule for {s}")  # pragma: no cover


def _ask(reason: str) -> Step:
    """Only for a merge that cannot be undone or that the project leaves to the owner."""
    return Step(Action.ASK_OWNER, reason, Waiting.OWNER)


def _stuck(s: Situation, reason: str) -> Step:
    """afk decides by itself, once for each ticket. After that the ticket rests in the report."""
    if s.record.decided:
        return Step(Action.PARK, f"{reason}; afk has already decided once")
    return Step(Action.DECIDE, reason)


def _merge(s: Situation, reason: str) -> Step:
    if s.cannot_undo and not s.record.allowed:
        return _ask(f"{reason}, {CANNOT_UNDO}: {s.cannot_undo}")
    return Step(Action.MERGE, reason)


def _wait(waiting: Waiting, reason: str) -> Step:
    return Step(Action.WAIT, reason, waiting)


def _outside_the_loop(s: Situation) -> Step | None:
    if s.state in FINISHED:
        return Step(Action.NOTHING, f"the ticket is {s.state}")
    if s.state is State.PARKED:
        return Step(Action.NOTHING, "parked: left alone until the owner takes it up again")
    if s.state is State.VERIFYING:
        return Step(Action.VERIFY, "merged; the criteria for after the merge are checked")
    if s.state is State.IDEA:
        return Step(Action.SHAPE, "the ticket is not ready yet")
    if s.open_question and not s.open_blockers:  # what comes first may answer it
        return Step(Action.DECIDE, s.open_question)
    if s.state is State.SHAPING:
        return Step(Action.SHAPE, "the ticket is not ready yet")
    return None


def _before_the_build(s: Situation) -> Step | None:
    if s.record.senior is Senior.RUNNING:
        return _wait(Waiting.SENIOR, "the senior is at work")
    if s.open_blockers:
        numbers = ", ".join(str(n) for n in s.open_blockers)
        return _wait(Waiting.DEPENDENCIES, f"waits for {numbers}")
    if s.record.commit:
        return None
    if s.record.empty_builds >= MAX_EMPTY_BUILDS:
        return _stuck(s, f"{s.record.empty_builds} builds in a row ended without a commit")
    return Step(Action.BUILD, "nothing is built yet")


def _sent_back(s: Situation) -> Step | None:
    if s.record.conflict and s.record.fruitless_merges >= MAX_REPAIRS:
        why = "nobody could bring the change together with the base branch"
        return Step(Action.SENIOR_ATTEMPT, why) if senior_available(s) else _stuck(s, why)
    if s.record.conflict:
        return Step(Action.REPAIR, "the base branch conflicts with the change")
    return Step(Action.REPAIR, "it was sent back") if s.record.sent_back else None


def _known_repair(s: Situation) -> Step | None:
    """A repair that is owed anyway makes a new commit, so nobody waits for CI on the old one."""
    r = s.record
    if s.ci not in (Ci.PENDING, Ci.ENVIRONMENT) or r.accepted or r.hold:
        return None
    if r.repairs >= MAX_REPAIRS:
        return None
    if r.repair_owed:
        return _after_requests(s)
    if r.approved and r.architect_approved is False and r.passes < MAX_PASSES:
        return Step(Action.REPAIR, "the architect asks for changes")
    return None


def _ci(s: Situation) -> Step | None:
    if s.ci is Ci.PENDING:
        return _wait(Waiting.CI, "CI is still running")
    if s.ci is Ci.ENVIRONMENT:
        return _wait(Waiting.ENVIRONMENT, "the CI system failed, not the change")
    return None


def _accepted(s: Situation) -> Step | None:
    if s.record.accepted and s.ci is not Ci.FAILED:
        return _merge(s, "the owner accepted this commit")
    return None


def _before_the_first_review(s: Situation) -> Step | None:
    r = s.record
    if r.passes or r.hold or s.ci is not Ci.FAILED:
        return None
    if r.repairs_before_review < MAX_REPAIRS_BEFORE_REVIEW:
        n = r.repairs_before_review + 1
        return Step(
            Action.REPAIR, f"CI is red before the review ({n} of {MAX_REPAIRS_BEFORE_REVIEW})"
        )
    # The senior is not spent on a failure that nobody has looked at.
    return Step(Action.REVIEW, "CI is still red after two repairs; the review finds out why")


def _qa(s: Situation) -> Step | None:
    r = s.record
    profile = _missing_profile(s)
    if not profile or s.ci is Ci.FAILED or r.verdict is Verdict.OWNER:
        return None
    last = r.qa.get(profile)
    result = last.result if last else None
    if result is QaResult.FAIL:
        return None  # a result for the next review, not a reason to wait
    if result is QaResult.ENVIRONMENT:
        return _wait(Waiting.ENVIRONMENT, f"{profile} failed because of its environment")
    if result is QaResult.UNSUPPORTED:
        return _wait(Waiting.QA_MACHINE, f"{profile} cannot run on this machine")
    if r.fruitless_qa.get(profile, 0) >= MAX_FRUITLESS_QA:
        return _stuck(s, f"{profile} ran {r.fruitless_qa[profile]} times and proved nothing")
    return Step(Action.RUN_QA, f"{profile} has no result for this commit", qa_profile=profile)


def _missing_profile(s: Situation) -> str:
    runs = s.record.qa
    return next((p for p in s.qa_profiles if p not in runs or not runs[p].proves), "")


def _holds(s: Situation) -> Step | None:
    r = s.record
    hold = r.hold.verdict if r.hold else None
    if hold is Verdict.SCOPE_HOLD:
        return _stuck(s, "the review found the ticket itself unclear")
    if hold is Verdict.EVIDENCE_HOLD and r.hold and r.hold.ci is s.ci:
        # QA has already run. Nothing else will bring a new proof for this commit.
        return _stuck(s, "the review needs a proof that neither CI nor a QA profile brings")
    if r.passes == 0:
        return Step(Action.REVIEW, "first review: everything that blocks")
    if r.verdict is Verdict.OWNER:
        return _stuck(s, "the last review still blocks after the limit")
    # The newest word counts: a handover to the senior outranks an older approval.
    if hold is Verdict.AWAITING_SENIOR or r.verdict is Verdict.SENIOR:
        return _senior(s, "the review handed the repair to the senior")
    return None


def _after_approval(s: Situation) -> Step | None:
    r = s.record
    if r.verdict is not Verdict.APPROVED:
        return None
    if not r.approved:
        return _review_again(s, "there are commits after the approval")
    if s.ci is Ci.FAILED:
        return _review_again(s, "CI is red on the approved commit", _senior)
    profile = _missing_profile(s)
    if profile:
        why = f"{profile} failed on the approved commit"
        return _review_again(s, why, _senior)
    lane = LANES[s.lane]
    architect = (
        s.architect_on_standard if lane.architect_reviews is None else lane.architect_reviews
    )
    if architect and r.architect_approved is None:
        return Step(Action.ARCHITECT_REVIEW, "approved; the architect looks at it next")
    if not architect or r.architect_approved:
        if s.lane in s.auto_merge:
            return _merge(s, "approved")
        return _ask("approved; the owner decides about the merge")
    # A repair needs one more pass afterwards. Without both, a second round of reviews would begin.
    if r.repairs < MAX_REPAIRS and r.passes < MAX_PASSES:
        return Step(Action.REPAIR, "the architect asks for changes")
    return _stuck(s, "the architect asks for changes and the review budget is spent")


def _review_again(
    s: Situation, why: str, otherwise: Callable[[Situation, str], Step] = _stuck
) -> Step:
    if s.record.passes < MAX_PASSES:
        return Step(Action.REVIEW, f"{why}; review {s.record.passes + 1} looks at it")
    return otherwise(s, f"{why} and the review budget is spent")


def _after_requests(s: Situation) -> Step:
    r = s.record
    if r.repair_owed and r.repairs >= MAX_REPAIRS:
        return _stuck(s, "changes are requested, but both repairs are spent")
    if r.repair_owed:
        return Step(Action.REPAIR, f"answers request {r.requests} of {MAX_REQUESTS}")
    if r.requests >= MAX_REQUESTS and s.ci is Ci.FAILED:
        return _senior(s, "CI is red after the second repair")
    return _review_again(s, "the repair is done")


def _senior(s: Situation, why: str) -> Step:
    if s.record.senior is Senior.SUBMITTED and s.record.passes < MAX_PASSES:
        return Step(Action.REVIEW, "last review, of the senior's repair")
    if senior_available(s):
        return Step(Action.SENIOR_ATTEMPT, why)
    return _stuck(s, f"{why}; there is no senior attempt left")


def senior_available(s: Situation) -> bool:
    return s.record.senior is Senior.AVAILABLE and LANES[s.lane].senior_attempt


def _within_the_fast_lane(s: Situation, step: Step) -> Step:
    """A fast ticket has one build, one review, one repair and one look at the repair."""
    r = s.record
    too_much = (
        step.action is Action.SENIOR_ATTEMPT
        or (step.action is Action.REPAIR and r.repairs + r.repairs_before_review >= 1)
        or (step.action is Action.REVIEW and r.passes >= 2)
    )
    if s.lane is Lane.FAST and too_much:
        return Step(Action.RAISE_LANE, f"needs more than the fast lane allows: {step.reason}")
    return step


def raise_lane(s: Situation) -> Situation:
    """What RAISE_LANE does."""
    return replace(s, lane=Lane.STANDARD) if s.lane is Lane.FAST else s
