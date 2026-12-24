import pytest

from afk.domain.proofs import (
    CiCase,
    CiJob,
    Outcome,
    WorkflowRun,
    after_merge_result,
    evidence_lines,
    look_up,
    needs_care,
    proof_problems,
    required_profiles,
)
from afk.domain.tickets import Criterion, Method, Proof

JOBS = (
    CiJob(
        "CI / Backend",
        "success",
        (
            CiCase("MatchTest > rejectsEmptyName()", Outcome.PASSED),
            CiCase("MatchTest > other()", Outcome.FAILED),
        ),
    ),
    CiJob("CI / Web", "success"),
)
RUN_HISTORY = (
    "A normal update of the implementation PR produces one `pull_request` run with all four "
    "checks and no `push` run for that commit."
)


def bad(text: str, method: Method, name: str = "") -> list[str]:
    return proof_problems([Criterion("AC1", text, Proof(method, name))], ["backend-smoke"])


def test_every_criterion_needs_a_proof() -> None:
    assert proof_problems([Criterion("AC1", "x")]) == ["AC1: no proof declared"]


@pytest.mark.parametrize(
    ("text", "method", "name", "fine"),
    [
        ("x", Method.DIFF, "", True),
        ("x", Method.CI, "", False),
        ("x", Method.CI, "web/server.test.mjs", False),  # a file is no test case
        ("x", Method.CI, "CI / Web", True),
        ("x", Method.QA, "nope", False),
        ("x", Method.QA, "backend-smoke", True),
        ("First main run is green (after merge)", Method.CI, "CI / Web", False),
        ("x", Method.AFTER_MERGE, "run push", False),
        ("Main is green (after merge)", Method.AFTER_MERGE, "", False),
        ("Main is green (after merge)", Method.AFTER_MERGE, "run push", True),
        (RUN_HISTORY, Method.DIFF, "", False),
        (RUN_HISTORY, Method.RUNS, "", True),
        ("The smoke passes.", Method.DIFF, "", False),
        ("The smoke passes.", Method.CI, "CI / Smoke", True),
        ("The guide separates emulator evidence from device checks.", Method.DIFF, "", True),
    ],
)
def test_the_method_has_to_fit_the_criterion(
    text: str, method: Method, name: str, fine: bool
) -> None:
    assert (bad(text, method, name) == []) == fine


def test_criteria_an_ordinary_test_does_not_prove() -> None:
    assert needs_care([Criterion("AC5", "Names are trimmed."), Criterion("AC6", RUN_HISTORY)]) == [
        "AC6"
    ]


def test_only_a_declaration_asks_for_a_qa_profile() -> None:
    smoke = Proof(Method.QA, "backend-smoke")
    assert required_profiles([Criterion("AC1", "See backend-smoke", Proof(Method.DIFF))]) == ()
    assert required_profiles(
        [Criterion("AC1", "x", smoke), Criterion("AC2", "y", smoke), Criterion("AC3", "z")]
    ) == ("backend-smoke",)


def test_ci_is_searched_by_test_case_then_by_job() -> None:
    assert look_up("MatchTest.rejectsEmptyName", JOBS)[0]
    passed, found = look_up("MatchTest", JOBS)
    assert not passed
    assert "2 matching case(s), 1 not passed: CI / Backend: MatchTest > other() = failed" in found
    assert look_up("ci / web", JOBS) == (True, "CI job CI / Web: success")
    passed, found = look_up("MatchTest.neverWritten", JOBS)
    assert not passed
    assert "NOT FOUND" in found


@pytest.mark.parametrize(
    ("name", "case", "same"),
    [
        ("StoreTests.keepsOrder", "AppTests.StoreTests keepsOrder", True),
        ("-[AppTests.StoreTests keepsOrder]", "AppTests.StoreTests keepsOrder", True),
        ("StoreTest", "StoreTest > keepsOrder()", True),
        ("StoreTest", "OtherStoreTestish > keepsOrder()", False),
        ("keeps the order", "reopening keeps the order of cards", True),
        ("keeps", "it keeps", True),
        ("the order", "reorder the orders", False),
        ("", "anything", False),
    ],
)
def test_a_test_name_is_found_across_tools(name: str, case: str, same: bool) -> None:
    job = CiJob("CI / iOS", "success", (CiCase(case, Outcome.PASSED),))
    assert look_up(name, [job])[0] == same


def test_a_skipped_case_and_a_line_in_the_log_are_no_proof() -> None:
    skipped = CiJob("CI", "success", (CiCase("ATest.ok", Outcome.SKIPPED),))
    assert not look_up("ATest.ok", [skipped])[0]
    passed, found = look_up("ATest.ok", [CiJob("CI", "success", (), ("ATest/ok OK",))])
    assert not passed
    assert "log line in CI" in found
    assert not look_up("CI / macOS", [CiJob("CI / macOS", "skipped")])[0]


def test_after_the_merge_exactly_one_run_per_workflow_counts() -> None:
    push = WorkflowRun("Tests", "push", "success", "u")
    assert after_merge_result("run push", (), [push])[0] is True
    assert after_merge_result("run push", (), [push, push])[0] is False
    assert after_merge_result("run push", (), [])[0] is False
    assert after_merge_result("run push", (), [WorkflowRun("Tests", "push", "failure")])[0] is False
    assert after_merge_result("run push", (), [WorkflowRun("T", "schedule", "success")])[0] is False


def test_after_the_merge_a_test_or_a_job_can_be_named() -> None:
    jobs = (
        CiJob("CI / Web", "failure"),
        CiJob("CI / Backend", "success", (CiCase("ATest > ok()", Outcome.PASSED),)),
    )
    assert after_merge_result("ATest.ok", jobs, [])[0] is True
    assert after_merge_result("CI / Web", jobs, [])[0] is False
    assert after_merge_result("BTest.no", jobs, [])[0] is False


def test_without_a_named_check_no_script_decides() -> None:
    passed, found = after_merge_result("", (), [WorkflowRun("Tests", "push", "success")])
    assert passed is None
    assert "does not say what to check" in found


def test_the_reviewer_gets_one_line_for_each_declared_proof() -> None:
    def line(proof: Proof, **found: object) -> str:
        return evidence_lines([Criterion("AC1", "x", proof)], **found)[0]  # type: ignore[arg-type]

    assert line(Proof(Method.CI, "CI / Web"), jobs=JOBS).endswith("CI job CI / Web: success")
    assert "was not read" in line(Proof(Method.CI, "CI / Web"))
    smoke = Proof(Method.QA, "backend-smoke")
    assert "pass; 23" in line(smoke, profiles={"backend-smoke": "pass; 23"})
    assert "no result" in line(smoke)
    assert "a; b" in line(Proof(Method.RUNS), history=["a", "b"])
    assert "not now" in line(Proof(Method.AFTER_MERGE, "run push"))
    assert line(Proof(Method.DIFF)).startswith("- AC1 [diff] judge it")
    assert evidence_lines([Criterion("AC1", "x")]) == []
