import pytest

from afk.domain.history import (
    ArchitectReviewed,
    BranchMoved,
    Ci,
    Event,
    Grant,
    OwnerAnswered,
    QaRan,
    QaResult,
    Record,
    Reviewed,
    Senior,
    SeniorMoved,
    Worked,
    add_up,
)
from afk.domain.review import Cause, Verdict

APPROVED, REQUEST = Verdict.APPROVED, Verdict.CHANGES_REQUESTED


def record(*events: Event) -> Record:
    return add_up(events)


def test_a_request_is_owed_a_repair_until_the_dev_worked() -> None:
    asked: list[Event] = [Worked("h1"), Reviewed(REQUEST, "h1", causes=(Cause("C1"),))]
    r = record(*asked)
    assert (r.passes, r.requests, r.repairs, r.repair_owed) == (1, 1, 0, True)
    assert r.causes == (Cause("C1"),)
    for repair in (Worked("h2"), Worked()):  # a commit, or an answer in words
        r = record(*asked, repair)
        assert (r.repairs, r.repair_owed) == (1, False)


def test_a_build_without_a_commit_is_no_change() -> None:
    r = record(Worked(), Worked())
    assert (r.commit, r.empty_builds) == ("", 2)
    assert record(Worked(), Worked("h1")).empty_builds == 0


def test_repairs_before_the_first_review_have_their_own_count() -> None:
    r = record(Worked("h1"), Worked("h2"), Reviewed(REQUEST, "h2"), Worked("h3"))
    assert (r.repairs_before_review, r.repairs) == (1, 1)


@pytest.mark.parametrize(
    "verdict", [Verdict.EVIDENCE_HOLD, Verdict.SCOPE_HOLD, Verdict.AWAITING_SENIOR]
)
def test_a_hold_uses_up_no_pass(verdict: Verdict) -> None:
    r = record(Worked("h1"), Reviewed(verdict, "h1"))
    assert (r.passes, r.requests, r.verdict) == (0, 0, None)
    assert r.hold is not None


def test_an_approval_belongs_to_one_commit() -> None:
    approved: list[Event] = [Worked("h1"), Reviewed(APPROVED, "h1"), ArchitectReviewed(True, "h1")]
    assert record(*approved).approved
    assert record(*approved).architect_approved
    for moved in (Worked("h2"), BranchMoved("h2", same_change=False)):
        r = record(*approved, moved)
        assert (r.approved, r.architect_approved) == (False, None)
    late = record(
        Worked("h1"), Worked("h2"), Reviewed(APPROVED, "h1"), ArchitectReviewed(True, "h1")
    )
    assert (late.commit, late.passes) == ("h2", 1)
    assert (late.approved, late.architect_approved) == (False, None)


def test_a_rebase_of_the_same_change_keeps_the_approvals_but_not_qa() -> None:
    r = record(
        Worked("h1"),
        QaRan("smoke", QaResult.PASS, "h1", passed=1),
        Reviewed(APPROVED, "h1"),
        ArchitectReviewed(True, "h1"),
        BranchMoved("h2", same_change=True),
    )
    assert (r.commit, r.approved, r.architect_approved, r.qa) == ("h2", True, True, {})


def test_an_approval_covers_the_small_fixes_of_the_reviewer() -> None:
    r = record(Worked("h1"), Reviewed(APPROVED, "h1", polished="h2"))
    assert (r.commit, r.approved, r.passes) == ("h2", True, 1)
    assert not record(Worked("h1"), Reviewed(APPROVED, "h1", polished="h2"), Worked("h3")).approved


@pytest.mark.parametrize(
    ("run", "proves"),
    [
        (QaRan("web", QaResult.PASS, "h1", passed=1), True),
        (QaRan("web", QaResult.PASS, "h1", passed=0), False),
        (QaRan("web", QaResult.PASS, "h1", passed=3, failed=1), False),
        (QaRan("web", QaResult.PASS, "h1", passed=1, of_product=False), False),
        (QaRan("web", QaResult.PASS, "h1", passed=1, cleaned_up=False), False),
        (QaRan("web", QaResult.FAIL, "h1", passed=1), False),
    ],
)
def test_what_counts_as_a_qa_proof(run: QaRan, proves: bool) -> None:
    assert record(Worked("h1"), run).qa["web"].proves == proves


def test_a_qa_result_belongs_to_one_commit() -> None:
    proof = QaRan("web", QaResult.PASS, "h1", passed=1)
    assert record(Worked("h1"), Worked("h2"), proof).qa == {}
    assert record(Worked("h1"), proof, Worked("h2")).qa == {}


def test_a_later_qa_run_replaces_the_earlier_one() -> None:
    r = record(
        Worked("h1"),
        QaRan("web", QaResult.PASS, "h1", passed=1),
        QaRan("web", QaResult.FAIL, "h1", failed=1),
    )
    assert not r.qa["web"].proves


def test_an_evidence_hold_ends_with_new_input() -> None:
    held: list[Event] = [Worked("h1"), Reviewed(Verdict.EVIDENCE_HOLD, "h1", ci=Ci.GREEN)]
    assert record(*held).hold
    for news in (
        QaRan("web", QaResult.FAIL, "h1", failed=1),
        Worked("h2"),
        OwnerAnswered(Grant.GO_ON),
        OwnerAnswered(Grant.FRESH_BUDGET),
    ):
        assert record(*held, news).hold is None


def test_a_scope_hold_ends_only_with_an_answer() -> None:
    held: list[Event] = [Worked("h1"), Reviewed(Verdict.SCOPE_HOLD, "h1")]
    assert record(*held, Worked("h2")).hold
    assert record(*held, OwnerAnswered(Grant.GO_ON)).hold is None


def test_the_owner_can_start_the_review_budget_again_but_not_the_senior() -> None:
    spent: list[Event] = [
        Worked("h1"),
        Reviewed(REQUEST, "h1"),
        Worked("h2"),
        Reviewed(REQUEST, "h2"),
        SeniorMoved(Senior.RUNNING),
        SeniorMoved(Senior.SUBMITTED, "h3"),
        Reviewed(Verdict.OWNER, "h3"),
    ]
    assert (record(*spent).passes, record(*spent).requests) == (3, 2)
    r = record(*spent, OwnerAnswered(Grant.FRESH_BUDGET))
    assert (r.passes, r.requests, r.repairs, r.verdict) == (0, 0, 0, None)
    assert r.senior is Senior.SUBMITTED
    assert record(*spent, OwnerAnswered(Grant.GO_ON)).passes == 3


def test_accepted_is_one_commit_or_the_same_change() -> None:
    accepted: list[Event] = [Worked("h1"), OwnerAnswered(Grant.ACCEPT)]
    assert record(*accepted).accepted
    assert record(*accepted, BranchMoved("h2", same_change=True)).accepted
    assert not record(*accepted, Worked("h2")).accepted


def test_there_is_one_senior_attempt() -> None:
    start = SeniorMoved(Senior.RUNNING)
    for end in (Senior.UNABLE, Senior.SUBMITTED):
        with pytest.raises(ValueError, match="cannot go from"):
            record(Worked("h1"), start, SeniorMoved(end), start)
    # A run that an account limit ended has not spent it.
    r = record(Worked("h1"), start, SeniorMoved(Senior.AVAILABLE), start)
    assert r.senior is Senior.RUNNING
