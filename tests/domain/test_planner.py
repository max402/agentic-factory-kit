from dataclasses import replace

import pytest

from afk.domain.history import (
    AfkDecided,
    ArchitectReviewed,
    BaseConflict,
    BranchMoved,
    Ci,
    Event,
    Grant,
    OwnerAnswered,
    QaRan,
    QaResult,
    Reviewed,
    Senior,
    SeniorMoved,
    Worked,
    add_up,
)
from afk.domain.lifecycle import Role, State
from afk.domain.planner import (
    ACTIONS,
    Action,
    Situation,
    Step,
    Waiting,
    next_step,
    raise_lane,
)
from afk.domain.review import Verdict
from afk.domain.tickets import Lane

BUILT = Worked("h1")
REQUEST_1 = (BUILT, Reviewed(Verdict.CHANGES_REQUESTED, "h1"))
REPAIRED_1 = (*REQUEST_1, Worked("h2"))
REQUEST_2 = (*REPAIRED_1, Reviewed(Verdict.CHANGES_REQUESTED, "h2"))
REPAIRED_2 = (*REQUEST_2, Worked("h3"))
SENIOR_DONE = (SeniorMoved(Senior.RUNNING), SeniorMoved(Senior.SUBMITTED, "s1"))
APPROVED = (BUILT, Reviewed(Verdict.APPROVED, "h1"))
SMOKE_PASSED = QaRan("smoke", QaResult.PASS, "h1", passed=1)


def step(
    *history: Event,
    ci: Ci = Ci.GREEN,
    lane: Lane = Lane.STANDARD,
    qa: tuple[str, ...] = (),
    state: State = State.CHECKING,
) -> Step:
    return next_step(
        Situation(state=state, lane=lane, record=add_up(history), ci=ci, qa_profiles=qa)
    )


# ---------------------------------------------------------------- before and after the work


@pytest.mark.parametrize(
    ("state", "action"),
    [
        (State.IDEA, Action.SHAPE),
        (State.SHAPING, Action.SHAPE),
        (State.READY, Action.BUILD),
        (State.VERIFYING, Action.VERIFY),
        (State.DONE, Action.NOTHING),
        (State.CANCELLED, Action.NOTHING),
        (State.DUPLICATE, Action.NOTHING),
        (State.PARKED, Action.NOTHING),
    ],
)
def test_the_state_decides_before_and_after_the_work(state: State, action: Action) -> None:
    assert step(state=state, ci=Ci.NONE).action is action


def test_an_open_question_comes_before_any_work() -> None:
    got = next_step(Situation(State.READY, open_question="Which colour?"))
    assert (got.action, got.reason) == (Action.DECIDE, "Which colour?")
    # A merged or finished ticket has nothing left to ask about.
    assert next_step(Situation(State.DONE, open_question="?")).action is Action.NOTHING


def test_open_blockers_are_waited_for() -> None:
    got = next_step(Situation(State.READY, open_blockers=(7, 9)))
    assert (got.waiting, got.reason) == (Waiting.DEPENDENCIES, "waits for 7, 9")


def test_builds_without_a_commit_do_not_go_on_forever() -> None:
    assert step(Worked(), state=State.READY).action is Action.BUILD
    assert step(Worked(), Worked(), state=State.READY).action is Action.DECIDE
    answered = OwnerAnswered(Grant.GO_ON)
    assert step(Worked(), Worked(), answered, state=State.READY).action is Action.BUILD


# ---------------------------------------------------------------- the review budget


def test_the_whole_ladder() -> None:
    assert step(BUILT).action is Action.REVIEW
    first = step(*REQUEST_1)
    assert (first.action, first.role) == (Action.REPAIR, Role.DEV)
    assert "request 1 of 2" in first.reason
    second = step(*REPAIRED_1)
    assert second.action is Action.REVIEW
    assert "review 2" in second.reason
    assert "request 2 of 2" in step(*REQUEST_2).reason
    assert "review 3" in step(*REPAIRED_2).reason
    waiting = (*REPAIRED_2, Reviewed(Verdict.AWAITING_SENIOR, "h3"))
    assert step(*waiting).action is Action.SENIOR_ATTEMPT
    assert step(*waiting).role is Role.SENIOR_DEV
    last = step(*waiting, *SENIOR_DONE)
    assert (last.action, last.reason) == (Action.REVIEW, "last review, of the senior's repair")
    lost = (*waiting, *SENIOR_DONE, Reviewed(Verdict.OWNER, "s1"))
    assert step(*lost).action is Action.DECIDE


def test_a_fresh_budget_starts_with_a_review() -> None:
    lost = (*REPAIRED_2, *SENIOR_DONE, Reviewed(Verdict.OWNER, "s1"))
    assert step(*lost, OwnerAnswered(Grant.FRESH_BUDGET)).action is Action.REVIEW
    assert step(*lost, OwnerAnswered(Grant.ACCEPT)).action is Action.MERGE


def test_the_second_pass_can_hand_over_to_the_senior() -> None:
    handed = (*REPAIRED_1, Reviewed(Verdict.SENIOR, "h2"))
    assert step(*handed).action is Action.SENIOR_ATTEMPT
    running = step(*handed, SeniorMoved(Senior.RUNNING), ci=Ci.FAILED, qa=("smoke",))
    assert running.waiting is Waiting.SENIOR  # nothing else starts meanwhile
    unable = (SeniorMoved(Senior.RUNNING), SeniorMoved(Senior.UNABLE))
    assert step(*handed, *unable).action is Action.DECIDE
    interrupted = (SeniorMoved(Senior.RUNNING), SeniorMoved(Senior.AVAILABLE))
    assert step(*handed, *interrupted).action is Action.SENIOR_ATTEMPT


def test_red_ci_after_the_second_repair_goes_to_the_senior_first() -> None:
    assert step(*REPAIRED_2, ci=Ci.FAILED).action is Action.SENIOR_ATTEMPT
    # After the first repair the review still looks at it.
    assert step(*REPAIRED_1, ci=Ci.FAILED).action is Action.REVIEW


@pytest.mark.parametrize("ci", [Ci.GREEN, Ci.FAILED])
def test_a_handover_outranks_an_older_approval(ci: Ci) -> None:
    # Seen for real: the reviewer was asked again although it had handed over to the senior.
    approved = (*REPAIRED_1, Reviewed(Verdict.APPROVED, "h2"), Worked("h3"))
    handed = (*approved, Reviewed(Verdict.AWAITING_SENIOR, "h3"))
    assert step(*handed, ci=ci).action is Action.SENIOR_ATTEMPT
    assert step(*handed, *SENIOR_DONE).action is Action.REVIEW
    assert step(*approved).action is Action.REVIEW


# ---------------------------------------------------------------- CI


def test_waiting_for_ci_uses_up_nothing() -> None:
    got = step(*REPAIRED_1, ci=Ci.PENDING)
    assert (got.action, got.waiting, got.state) == (Action.WAIT, Waiting.CI, State.CHECKING)


def test_a_failure_of_the_ci_system_is_no_repair() -> None:
    assert step(BUILT, ci=Ci.ENVIRONMENT).waiting is Waiting.ENVIRONMENT


@pytest.mark.parametrize("ci", [Ci.PENDING, Ci.ENVIRONMENT])
def test_a_repair_that_is_owed_anyway_does_not_wait_for_ci(ci: Ci) -> None:
    moved = BranchMoved("m1", same_change=True)
    assert step(*REQUEST_1, moved, ci=ci).action is Action.REPAIR
    objected = (*APPROVED, ArchitectReviewed(approved=False, commit="h1"), moved)
    assert step(*objected, ci=ci, lane=Lane.CAREFUL).action is Action.REPAIR
    # Without a repair left, or with the owner's word, there is nothing to start early.
    assert step(*REPAIRED_2, ci=ci).action is Action.WAIT
    assert step(*REQUEST_1, OwnerAnswered(Grant.ACCEPT), ci=ci).action is Action.WAIT


def test_a_broken_environment_is_tried_again_and_asks_nobody() -> None:
    ci = Situation(State.CHECKING, record=add_up([BUILT]), ci=Ci.ENVIRONMENT)
    broken = add_up([BUILT, QaRan("smoke", QaResult.ENVIRONMENT, "h1")])
    qa = Situation(State.CHECKING, record=broken, ci=Ci.GREEN, qa_profiles=("smoke",))
    assert next_step(ci).waiting is next_step(qa).waiting is Waiting.ENVIRONMENT


def test_red_ci_before_the_first_review_is_repaired_twice() -> None:
    assert step(BUILT, ci=Ci.FAILED).action is Action.REPAIR
    assert step(BUILT, Worked("h2"), ci=Ci.FAILED).action is Action.REPAIR
    third = step(BUILT, Worked("h2"), Worked("h3"), ci=Ci.FAILED)
    assert third.action is Action.REVIEW  # not the senior: nobody has looked at it yet


# ---------------------------------------------------------------- QA


def test_a_required_profile_runs_before_the_review() -> None:
    got = step(BUILT, qa=("smoke",))
    assert (got.action, got.qa_profile, got.role) == (Action.RUN_QA, "smoke", Role.QA)
    assert step(*REPAIRED_1, qa=("smoke",)).action is Action.RUN_QA
    assert step(BUILT, SMOKE_PASSED, qa=("smoke",)).action is Action.REVIEW
    assert step(BUILT, SMOKE_PASSED, qa=("smoke", "web")).qa_profile == "web"


def test_a_failed_profile_is_a_result_for_the_review() -> None:
    failed = QaRan("smoke", QaResult.FAIL, "h1", failed=1)
    assert step(BUILT, failed, qa=("smoke",)).action is Action.REVIEW
    got = step(*APPROVED, failed, qa=("smoke",))
    assert got.action is Action.REVIEW
    assert "smoke failed" in got.reason


@pytest.mark.parametrize(
    ("result", "waiting"),
    [
        (QaResult.ENVIRONMENT, Waiting.ENVIRONMENT),
        (QaResult.UNSUPPORTED, Waiting.QA_MACHINE),
    ],
)
def test_a_profile_that_could_not_run_is_waited_for(result: QaResult, waiting: Waiting) -> None:
    got = step(BUILT, QaRan("smoke", result, "h1"), qa=("smoke",))
    assert (got.action, got.waiting) == (Action.WAIT, waiting)


def test_a_profile_that_proves_nothing_is_tried_twice() -> None:
    nothing = QaRan("smoke", QaResult.MISSING, "h1")
    assert step(BUILT, nothing, qa=("smoke",)).action is Action.RUN_QA
    assert step(BUILT, nothing, nothing, qa=("smoke",)).action is Action.DECIDE


# ---------------------------------------------------------------- holds


def test_an_evidence_hold_asks_the_owner_as_long_as_nothing_changed() -> None:
    held = (BUILT, Reviewed(Verdict.EVIDENCE_HOLD, "h1", ci=Ci.GREEN))
    assert step(*held).action is Action.DECIDE
    assert step(*held, ci=Ci.FAILED).action is not Action.DECIDE
    assert step(*held, OwnerAnswered(Grant.GO_ON)).action is Action.REVIEW


def test_a_scope_hold_asks_the_owner() -> None:
    held = (BUILT, Reviewed(Verdict.SCOPE_HOLD, "h1"))
    assert step(*held).action is Action.DECIDE
    assert step(*held, OwnerAnswered(Grant.GO_ON)).action is Action.REVIEW


# ---------------------------------------------------------------- after the approval


def test_an_approval_leads_to_the_merge() -> None:
    assert step(*APPROVED, lane=Lane.FAST).action is Action.MERGE
    moved = BranchMoved("h2", same_change=True)
    assert step(*APPROVED, moved, lane=Lane.FAST).action is Action.MERGE
    assert step(*APPROVED, BranchMoved("h2", same_change=False)).action is Action.REVIEW


def test_the_architect_looks_at_standard_tickets_unless_the_project_turns_it_off() -> None:
    assert step(*APPROVED).action is Action.ARCHITECT_REVIEW
    looked = ArchitectReviewed(approved=True, commit="h1")
    assert step(*APPROVED, looked).action is Action.MERGE

    def without(lane: Lane) -> Action:
        s = Situation(State.CHECKING, lane, add_up(APPROVED), Ci.GREEN, architect_on_standard=False)
        return next_step(s).action

    assert without(Lane.STANDARD) is Action.MERGE
    assert without(Lane.CAREFUL) is Action.ARCHITECT_REVIEW


@pytest.mark.parametrize("ci", list(Ci))
def test_a_ticket_that_is_sent_back_gets_a_repair_first_and_a_fresh_budget(ci: Ci) -> None:
    sent = (*REPAIRED_2, Reviewed(Verdict.OWNER, "h3"), OwnerAnswered(Grant.SEND_BACK))
    assert step(*sent, ci=ci).action is Action.REPAIR
    # That repair uses up nothing, with or without a new commit.
    for commit in ("h4", ""):
        after = add_up((*sent, Worked(commit)))
        assert (after.passes, after.repairs, after.repairs_before_review) == (0, 0, 0)
        assert step(*sent, Worked(commit)).action is Action.REVIEW
    # The owner's next answer replaces this one, and nothing is sent back before it is built.
    assert step(*sent, OwnerAnswered(Grant.ACCEPT)).action is Action.MERGE
    empty = (Worked(), Worked(), OwnerAnswered(Grant.SEND_BACK))
    assert step(*empty, state=State.READY).action is Action.BUILD


def test_the_project_can_turn_merging_alone_off() -> None:
    def approved(lane: Lane, auto_merge: frozenset[Lane], *more: Event) -> Action:
        record = add_up((*APPROVED, ArchitectReviewed(approved=True, commit="h1"), *more))
        return next_step(
            Situation(State.CHECKING, lane, record, Ci.GREEN, auto_merge=auto_merge)
        ).action

    only_fast = frozenset({Lane.FAST})
    assert approved(Lane.FAST, only_fast) is Action.MERGE
    assert approved(Lane.STANDARD, only_fast) is Action.ASK_OWNER
    assert approved(Lane.FAST, frozenset()) is Action.ASK_OWNER
    assert approved(Lane.FAST, frozenset(), OwnerAnswered(Grant.ACCEPT)) is Action.MERGE
    assert approved(Lane.CAREFUL, only_fast) is Action.ASK_OWNER
    assert approved(Lane.CAREFUL, frozenset(Lane)) is Action.MERGE


def test_red_ci_on_the_approved_commit_is_reviewed_again() -> None:
    assert step(*APPROVED, ci=Ci.FAILED).action is Action.REVIEW
    last = (*REPAIRED_2, Reviewed(Verdict.APPROVED, "h3"))
    assert step(*last, ci=Ci.FAILED).action is Action.SENIOR_ATTEMPT
    assert step(*last, Worked("h4")).action is Action.DECIDE


def test_an_accepted_commit_still_needs_green_ci() -> None:
    accepted = (*REQUEST_1, OwnerAnswered(Grant.ACCEPT))
    assert step(*accepted).action is Action.MERGE
    assert step(*accepted, ci=Ci.PENDING).waiting is Waiting.CI
    assert step(*accepted, ci=Ci.FAILED).action is not Action.MERGE


# ---------------------------------------------------------------- lanes


def careful(*history: Event) -> Step:
    return step(*history, lane=Lane.CAREFUL)


def test_the_careful_lane_always_has_an_architect() -> None:
    assert careful(*APPROVED).role is Role.ARCHITECT
    seen = (*APPROVED, ArchitectReviewed(True, "h1"))
    assert careful(*seen).action is Action.MERGE


def test_the_careful_lane_has_no_senior_attempt() -> None:
    assert careful(*REPAIRED_1, Reviewed(Verdict.SENIOR, "h2")).action is Action.DECIDE


def test_changes_for_the_architect_are_a_repair_and_a_review_not_a_new_round() -> None:
    objects = (*APPROVED, ArchitectReviewed(False, "h1"))
    assert careful(*objects).action is Action.REPAIR
    assert careful(*objects, Worked()).action is Action.ARCHITECT_REVIEW  # answered in words
    assert careful(*objects, Worked("h2")).action is Action.REVIEW
    spent = (*REPAIRED_2, Reviewed(Verdict.APPROVED, "h3"), ArchitectReviewed(False, "h3"))
    assert careful(*spent).action is Action.DECIDE


def test_repairs_for_the_architect_count_towards_the_limit() -> None:
    # Found by the random tickets: this led to a third repair.
    twice = (ArchitectReviewed(False, "h1"), Worked(), ArchitectReviewed(False, "h1"), Worked("h2"))
    blocked = (*APPROVED, *twice, Reviewed(Verdict.CHANGES_REQUESTED, "h2"))
    assert careful(*blocked).action is Action.DECIDE


def test_the_fast_lane_ends_after_one_repair() -> None:
    def fast(*history: Event, ci: Ci = Ci.GREEN) -> Action:
        return step(*history, ci=ci, lane=Lane.FAST).action

    assert fast(BUILT) is Action.REVIEW
    assert fast(*REQUEST_1) is Action.REPAIR
    assert fast(*REPAIRED_1) is Action.REVIEW
    assert fast(*REPAIRED_1, Reviewed(Verdict.APPROVED, "h2")) is Action.MERGE
    assert fast(*REQUEST_2) is Action.RAISE_LANE
    assert fast(*REPAIRED_1, Reviewed(Verdict.SENIOR, "h2")) is Action.RAISE_LANE
    assert fast(BUILT, Worked("h2"), ci=Ci.FAILED) is Action.RAISE_LANE


def test_a_raised_ticket_goes_on_where_it_was() -> None:
    fast = Situation(State.REVIEWING, Lane.FAST, add_up(REQUEST_2), Ci.GREEN)
    standard = raise_lane(fast)
    assert standard == replace(fast, lane=Lane.STANDARD)
    assert next_step(standard).action is Action.REPAIR
    assert raise_lane(replace(fast, lane=Lane.CAREFUL)).lane is Lane.CAREFUL


def test_every_action_says_who_and_where() -> None:
    assert set(ACTIONS) == set(Action)
    nobody = {a for a, (role, _) in ACTIONS.items() if role is None}
    assert nobody == {Action.NOTHING, Action.WAIT}


def test_afk_decides_once_and_then_the_ticket_rests() -> None:
    nothing = (Worked(), Worked())
    assert step(*nothing, state=State.READY).action is Action.DECIDE
    again = (*nothing, AfkDecided(Grant.GO_ON))
    assert step(*again, state=State.READY).action is Action.BUILD
    got = step(*again, *nothing, state=State.READY)
    assert (got.action, got.state) == (Action.PARK, State.PARKED)


@pytest.mark.parametrize("grant", [Grant.ACCEPT, Grant.ALLOW])
def test_afk_cannot_give_the_answers_of_the_owner(grant: Grant) -> None:
    with pytest.raises(ValueError, match="only the owner"):
        AfkDecided(grant)


def test_a_merge_that_cannot_be_undone_waits_for_the_owner() -> None:
    def merge(*more: Event) -> Step:
        record = add_up((*APPROVED, ArchitectReviewed(True, "h1"), *more))
        drops = "it drops a table"
        return next_step(Situation(State.CHECKING, record=record, ci=Ci.GREEN, cannot_undo=drops))

    assert (merge().action, "drops a table" in merge().reason) == (Action.ASK_OWNER, True)
    # Good enough is not the same answer as go on.
    assert merge(OwnerAnswered(Grant.ACCEPT)).action is Action.ASK_OWNER
    allowed = OwnerAnswered(Grant.ALLOW)
    assert merge(allowed).action is Action.MERGE
    # The answer was for one commit, even if the change itself is the same.
    assert merge(allowed, BranchMoved("h2", same_change=True)).action is Action.ASK_OWNER


def test_what_comes_first_may_answer_an_open_question() -> None:
    got = next_step(Situation(State.READY, open_question="Which colour?", open_blockers=(3,)))
    assert got.waiting is Waiting.DEPENDENCIES
    assert next_step(Situation(State.IDEA, open_question="Which?")).action is Action.SHAPE


def test_a_conflict_that_nobody_settles_goes_to_the_senior_and_then_ends() -> None:
    def after(*events: Event) -> Action:
        return next_step(Situation(State.CHECKING, record=add_up((*tried, *events)))).action

    tried = (BUILT, BaseConflict())
    assert after(Worked()) is Action.REPAIR
    assert after(Worked(), Worked()) is Action.SENIOR_ATTEMPT
    unable = (Worked(), Worked(), SeniorMoved(Senior.RUNNING), SeniorMoved(Senior.UNABLE))
    assert after(*unable) is Action.DECIDE
    again = (*unable, AfkDecided(Grant.GO_ON))
    assert after(*again) is Action.REPAIR
    assert after(*again, Worked(), Worked()) is Action.PARK
    assert add_up((*tried, Worked(), Worked("h2"))).fruitless_merges == 0
