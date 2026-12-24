"""The review budget: what a finished review leads to, and when it has to stop.

At most two requests for changes, three counted passes and one senior attempt for each ticket.
Waiting, holds and collecting proof use up none of them.
"""

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from afk.domain.tickets import Criterion

MAX_REQUESTS = 2
MAX_PASSES = 3
MAX_REPAIRS = 2
MAX_REPAIRS_BEFORE_REVIEW = 2


class Disposition(StrEnum):
    """What the newest review says about a cause."""

    OPEN = "open"  # new in this review
    RESOLVED = "resolved"
    STILL_FAILING = "still_failing"
    REGRESSED = "regressed"
    AWAITING_EVIDENCE = "awaiting_evidence"
    WITHDRAWN = "withdrawn"


class Verdict(StrEnum):
    APPROVED = "approved"
    CHANGES_REQUESTED = "changes_requested"
    SENIOR = "senior"  # the second pass hands the repair to the senior, without a request
    OWNER = "owner"  # the last pass failed and there is no senior attempt
    # These use up no pass:
    AWAITING_SENIOR = "awaiting_senior"  # the last pass goes on after the senior attempt
    EVIDENCE_HOLD = "evidence_hold"  # a proof is missing
    SCOPE_HOLD = "scope_hold"  # the ticket itself is unclear


COUNTED = frozenset({Verdict.APPROVED, Verdict.CHANGES_REQUESTED, Verdict.SENIOR, Verdict.OWNER})


@dataclass(frozen=True)
class Cause:
    """One defect. Several findings can be symptoms of the same cause."""

    id: str
    disposition: Disposition = Disposition.OPEN
    blocking: bool = True
    duplicate_of: str = ""


@dataclass(frozen=True)
class Flaw:
    """The approach itself cannot meet a criterion, so another repair of the same kind is no use."""

    cause: str
    criterion: str
    why: str


class Outlook(StrEnum):
    NEEDS_EVIDENCE = "needs_evidence"
    NEEDS_SENIOR = "needs_senior"
    GOES_ON = "goes_on"


@dataclass(frozen=True)
class Progress:
    outlook: Outlook
    assessed: int
    failing: int
    reason: str


def progress(causes: Iterable[Cause], flaw: Flaw | None = None) -> Progress:
    """Whether the first repair got far enough for a second one by the same Dev.

    The senior takes over when more than half of the settled causes still fail. Exactly half stays
    with the Dev. Notes, duplicates and withdrawn causes don't count, and `causes` must not have
    the defects that are new in this review.
    """
    rows = {
        c.id: c
        for c in causes
        if c.blocking and not c.duplicate_of and c.disposition is not Disposition.WITHDRAWN
    }.values()
    if any(c.disposition is Disposition.AWAITING_EVIDENCE for c in rows):
        return Progress(Outlook.NEEDS_EVIDENCE, 0, 0, "a proof is missing to judge the repair")
    assessed = [c for c in rows if c.disposition is not Disposition.OPEN]
    failing = sum(c.disposition is not Disposition.RESOLVED for c in assessed)
    if flaw:
        return Progress(
            Outlook.NEEDS_SENIOR,
            len(assessed),
            failing,
            f"the approach cannot meet {flaw.criterion}: {flaw.why}",
        )
    outlook = Outlook.NEEDS_SENIOR if 2 * failing > len(assessed) else Outlook.GOES_ON
    return Progress(
        outlook, len(assessed), failing, f"{failing} of {len(assessed)} earlier causes still fail"
    )


@dataclass(frozen=True)
class Judgement:
    verdict: Verdict
    reason: str


def judge(  # noqa: PLR0913  each one is a fact of the review
    pass_number: int,
    causes: Sequence[Cause],
    known: Collection[str] = (),
    *,
    blocks: bool,
    flaw: Flaw | None = None,
    ci_failed: bool = False,
    senior_available: bool = True,
) -> Judgement:
    """What a finished review pass leads to.

    `known` has the causes of earlier passes. There is never a third request: a last pass that still
    blocks waits for the one senior attempt or for a decision.
    """
    if not blocks:
        return Judgement(Verdict.APPROVED, "nothing blocks")
    if pass_number >= MAX_PASSES:
        if senior_available:
            return Judgement(
                Verdict.AWAITING_SENIOR, "the last pass still blocks: one senior attempt first"
            )
        return Judgement(Verdict.OWNER, "the last pass still blocks")
    if pass_number == 1:
        return Judgement(Verdict.CHANGES_REQUESTED, "request 1 of 2: everything that blocks")
    so_far = progress([c for c in causes if c.id in known], flaw)
    # A red check or a new defect needs a repair anyway. Its proof cannot arrive on this commit, so
    # a hold would leave the ticket lying there.
    repair_anyway = ci_failed or any(
        c.blocking and c.id not in known and c.disposition is Disposition.OPEN for c in causes
    )
    if so_far.outlook is Outlook.NEEDS_EVIDENCE and not repair_anyway:
        return Judgement(Verdict.EVIDENCE_HOLD, so_far.reason)
    if so_far.outlook is Outlook.NEEDS_SENIOR and senior_available:
        return Judgement(Verdict.SENIOR, f"the senior takes over: {so_far.reason}")
    return Judgement(Verdict.CHANGES_REQUESTED, f"request 2 of 2: {so_far.reason}")


# ---------------------------------------------------------------- the reviewer's answer


class Status(StrEnum):
    PASS = "pass"  # noqa: S105  not a password
    FAIL = "fail"
    UNCLEAR = "unclear"
    AFTER_MERGE = "after_merge"


@dataclass(frozen=True)
class Answer:
    """What the reviewer says about one criterion."""

    criterion: str
    status: Status
    evidence: str = ""


def blocks_anyway(
    answers: Iterable[Answer], *, blocking_finding: bool, ci_failed: bool = False
) -> bool:
    """Whether the change needs a repair no matter which proof is still missing."""
    return ci_failed or blocking_finding or any(a.status is Status.FAIL for a in answers)


def settle_answers(
    expected: Collection[str],
    decisions: Collection[str],
    answers: Sequence[Answer],
    *,
    blocking_finding: bool,
) -> tuple[list[Answer], list[str]]:
    """The answers without rows nobody asked for, and the criteria that were taken out.

    An owner's decision counts like a criterion. Another extra row goes only when nothing is lost
    with it: it passed, or a blocking finding sends the change back in any case. What stays is
    refused by `answer_problems`.
    """
    wanted = {*expected, *decisions}
    extra = [
        a
        for a in answers
        if a.criterion not in wanted and (blocking_finding or a.status is Status.PASS)
    ]
    return [a for a in answers if a not in extra], [a.criterion for a in extra]


def answer_problems(
    expected: Collection[str], decisions: Collection[str], answers: Iterable[Answer]
) -> list[str]:
    """A review needs exactly one answer with evidence for each criterion."""
    out = []
    seen: set[str] = set()
    for a in answers:
        if a.criterion in seen:
            out.append(f"{a.criterion}: answered twice")
        seen.add(a.criterion)
        if a.criterion not in expected and a.criterion not in decisions:
            out.append(f"{a.criterion}: is not in the ticket")
        if not a.evidence.strip() and a.status is not Status.AFTER_MERGE:
            out.append(f"{a.criterion}: no evidence")
    return out + [f"{i}: not answered" for i in expected if i not in seen]


def dropped_causes(known: Iterable[str], causes: Iterable[Cause]) -> list[str]:
    """Earlier causes that a later review says nothing about. Such a review does not count."""
    judged = {c.id for c in causes}
    return [i for i in known if i not in judged]


def keep_weight(known: Iterable[Cause], causes: Iterable[Cause]) -> tuple[Cause, ...]:
    """A later review says how an earlier cause is now, not whether it was a blocker or a note.

    Seen for real: a review called the repaired blockers notes and the old notes blockers. So the
    count said that nothing was repaired. A note may block only if the repair made it worse.
    """
    before = {c.id: c.blocking for c in known}

    def weight(c: Cause) -> bool:
        if before.get(c.id, c.blocking):
            return c.blocking or c.disposition is Disposition.RESOLVED
        return c.blocking and c.disposition is Disposition.REGRESSED

    return tuple(replace(c, blocking=weight(c)) if c.id in before else c for c in causes)


def criteria_changes(frozen: Iterable[Criterion], now: Iterable[Criterion]) -> list[str]:
    """What changed in the criteria since the first review froze them.

    A proof may still be declared or corrected. Everything else is a new ticket.
    """
    before, after = {c.id: c.text for c in frozen}, {c.id: c.text for c in now}
    return [
        f"{i}: " + ("added" if i not in before else "removed" if i not in after else "changed")
        for i in dict.fromkeys([*before, *after])
        if before.get(i) != after.get(i)
    ]


@dataclass(frozen=True)
class Word:
    """A review as others get to see it."""

    key: str  # the same one is never posted twice
    commit: str
    approved: bool
    text: str
