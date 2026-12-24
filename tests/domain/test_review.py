import pytest

from afk.domain.review import (
    Answer,
    Cause,
    Disposition,
    Flaw,
    Outlook,
    Status,
    Verdict,
    answer_problems,
    blocks_anyway,
    criteria_changes,
    dropped_causes,
    judge,
    keep_weight,
    progress,
    settle_answers,
)
from afk.domain.tickets import Criterion, Method, Proof

FAILS, FIXED = Disposition.STILL_FAILING, Disposition.RESOLVED
WAITS = Disposition.AWAITING_EVIDENCE


def causes(*dispositions: Disposition) -> list[Cause]:
    return [Cause(f"C{n}", d) for n, d in enumerate(dispositions, 1)]


@pytest.mark.parametrize(
    ("rows", "outlook"),
    [
        ([FAILS, FAILS, FAILS, FIXED, FIXED], Outlook.NEEDS_SENIOR),
        ([FAILS], Outlook.NEEDS_SENIOR),
        ([FAILS, Disposition.REGRESSED, FIXED, FIXED], Outlook.GOES_ON),  # exactly half
        ([FIXED], Outlook.GOES_ON),
        ([], Outlook.GOES_ON),
        ([WAITS, FIXED], Outlook.NEEDS_EVIDENCE),
    ],
)
def test_the_senior_comes_when_more_than_half_still_fails(
    rows: list[Disposition], outlook: Outlook
) -> None:
    assert progress(causes(*rows)).outlook is outlook


def test_duplicates_withdrawn_causes_and_notes_do_not_count() -> None:
    got = progress(
        [
            Cause("a", FAILS),
            Cause("b", FIXED),
            Cause("a2", FAILS, duplicate_of="a"),
            Cause("w", Disposition.WITHDRAWN),
            Cause("n", FAILS, blocking=False),
        ]
    )
    assert (got.outlook, got.assessed, got.failing) == (Outlook.GOES_ON, 2, 1)


def test_a_wrong_approach_goes_to_the_senior_at_once() -> None:
    got = progress(causes(FIXED), Flaw("C1", "AC1", "it never sees the event"))
    assert got.outlook is Outlook.NEEDS_SENIOR
    assert "AC1" in got.reason


def test_first_pass() -> None:
    assert judge(1, causes(FAILS), blocks=True).verdict is Verdict.CHANGES_REQUESTED
    assert judge(1, causes(FAILS), blocks=False).verdict is Verdict.APPROVED


def test_second_pass() -> None:
    known = ["C1", "C2", "C3"]
    mostly = causes(FAILS, FAILS, FIXED)
    assert judge(2, mostly, known, blocks=True).verdict is Verdict.SENIOR
    no_senior = judge(2, mostly, known, blocks=True, senior_available=False)
    assert no_senior.verdict is Verdict.CHANGES_REQUESTED
    half = causes(FAILS, FIXED)
    assert judge(2, half, known, blocks=True).verdict is Verdict.CHANGES_REQUESTED
    # New defects say nothing about the first repair.
    new = [*half, Cause("C9"), Cause("C10")]
    assert judge(2, new, known, blocks=True).verdict is Verdict.CHANGES_REQUESTED


def test_second_pass_holds_only_when_nothing_but_a_proof_is_missing() -> None:
    def verdict(*more: Cause, ci_failed: bool = False) -> Verdict:
        rows = [*causes(WAITS), *more]
        return judge(2, rows, ["C1"], blocks=True, ci_failed=ci_failed).verdict

    assert verdict() is Verdict.EVIDENCE_HOLD
    assert verdict(Cause("C4", blocking=False)) is Verdict.EVIDENCE_HOLD
    # Seen for real: a compile error left every cause without a proof, and the ticket lay there.
    assert verdict(ci_failed=True) is Verdict.CHANGES_REQUESTED
    assert verdict(Cause("C4")) is Verdict.CHANGES_REQUESTED


@pytest.mark.parametrize("pass_number", [3, 4])
@pytest.mark.parametrize("senior", [True, False])
def test_the_last_pass_never_asks_the_dev_again(pass_number: int, senior: bool) -> None:
    got = judge(pass_number, causes(FAILS), ["C1"], blocks=True, senior_available=senior)
    assert got.verdict is (Verdict.AWAITING_SENIOR if senior else Verdict.OWNER)


def test_a_later_review_must_judge_every_earlier_cause() -> None:
    assert dropped_causes(["C1", "C2"], causes(FAILS)) == ["C2"]
    assert dropped_causes(["C1"], causes(FAILS, FIXED)) == []


# ---------------------------------------------------------------- the reviewer's answer


def rows(*extra: tuple[str, Status]) -> list[Answer]:
    asked = [("AC1", Status.PASS), ("AC2", Status.PASS)]
    return [Answer(i, status, "e") for i, status in [*asked, *extra]]


def settle(answers: list[Answer], *, finding: bool = False) -> tuple[bool, list[str], list[str]]:
    kept, dropped = settle_answers(["AC1", "AC2"], ["OD1"], answers, blocking_finding=finding)
    problems = answer_problems(["AC1", "AC2"], ["OD1"], kept)
    return problems == [], dropped, [a.criterion for a in kept]


def test_a_failed_owner_decision_counts_like_a_criterion() -> None:
    answers = rows(("OD1", Status.FAIL))
    assert settle(answers) == (True, [], ["AC1", "AC2", "OD1"])
    assert blocks_anyway(answers, blocking_finding=False)


def test_an_extra_row_goes_only_when_nothing_is_lost() -> None:
    assert settle(rows(("AC3", Status.PASS))) == (True, ["AC3"], ["AC1", "AC2"])
    invented = rows(("AC5", Status.FAIL), ("AC6", Status.FAIL))
    assert settle(invented, finding=True) == (True, ["AC5", "AC6"], ["AC1", "AC2"])
    assert not settle(rows(("AC3", Status.FAIL)))[0]
    assert not settle(rows(("AC3", Status.UNCLEAR)))[0]


def test_omitted_double_and_empty_answers_are_refused() -> None:
    assert not settle(rows(("OD1", Status.PASS), ("OD1", Status.FAIL)), finding=True)[0]
    assert not settle(rows()[1:], finding=True)[0]
    assert answer_problems(["AC1"], [], [Answer("AC1", Status.UNCLEAR, "no result yet")]) == []
    assert answer_problems(["AC1"], [], [Answer("AC1", Status.UNCLEAR)]) == ["AC1: no evidence"]
    assert answer_problems(["AC1"], [], [Answer("AC1", Status.AFTER_MERGE)]) == []


def test_only_a_missing_proof_leaves_room_for_a_hold() -> None:
    unclear = [Answer("AC1", Status.PASS, "e"), Answer("AC2", Status.UNCLEAR, "e")]
    assert not blocks_anyway(unclear, blocking_finding=False)
    assert blocks_anyway(unclear, blocking_finding=True)
    assert blocks_anyway([], blocking_finding=False, ci_failed=True)


def test_criteria_are_frozen_but_a_proof_may_come_later() -> None:
    frozen = [Criterion("AC1", "a"), Criterion("AC2", "b")]
    assert criteria_changes(frozen, [Criterion("AC1", "a", Proof(Method.DIFF)), frozen[1]]) == []
    assert criteria_changes(frozen, [Criterion("AC1", "x"), Criterion("AC3", "c")]) == [
        "AC1: changed",
        "AC2: removed",
        "AC3: added",
    ]


def test_a_later_review_does_not_turn_notes_into_blockers() -> None:
    before = [
        Cause("C1"),
        Cause("C2"),
        Cause("C3"),
        *(Cause(f"C{n}", blocking=False) for n in (4, 5, 6)),
    ]
    later = [
        Cause("C1", FIXED, blocking=False),
        Cause("C2", FAILS),
        Cause("C3", FIXED, blocking=False),
        Cause("C4", FAILS),
        Cause("C5", Disposition.REGRESSED),
        Cause("C6", FAILS, blocking=False),
        Cause("C7"),
    ]
    got = keep_weight(before, later)
    assert [c.id for c in got if c.blocking] == ["C1", "C2", "C3", "C5", "C7"]
    assert (progress(got[:4]).failing, progress(got[:4]).assessed) == (1, 3)
    assert judge(2, got[:4], ["C1"], blocks=True).verdict is Verdict.CHANGES_REQUESTED


def test_a_blocker_may_become_a_note() -> None:
    assert not keep_weight([Cause("C1")], [Cause("C1", FAILS, blocking=False)])[0].blocking
