"""QA in a real checkout, with made-up agents."""

import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.config.project import QaProfile
from afk.domain.history import Ci, QaResult
from afk.domain.lifecycle import Role, State
from afk.domain.staffing import Candidate
from afk.domain.tickets import Criterion, Method, Proof
from afk.engine import answers
from afk.engine.checks import Checked
from afk.engine.crew import Done, Task
from afk.engine.report import collect
from afk.providers.tool import Outcome, Reply
from tests.engine.test_loop import PROJECT
from tests.engine.test_pulls import Team, World

QA = Candidate("tester", "p", level=1)
SMOKE = QaProfile("smoke", task="start it and look")
SUITE = QaProfile("suite", command="make suite")


class QaTeam(Team):
    def __init__(self, *profiles: QaProfile) -> None:
        super().__init__()
        roles = {**PROJECT.roles, Role.QA: (QA,)}
        self.project = replace(PROJECT, qa={p.name: p for p in profiles}, roles=roles)
        self.results: list[str] = []  # of the next trials; then all pass
        self.defects: list[str] = []
        self.tried: list[str] = []

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        if task.role is not Role.QA:
            return super().start(task, picked)
        picked()
        self.tried.append(task.prompt)
        (task.folder / "left-by-qa.txt").write_text("x", encoding="utf-8")
        result = self.results.pop(0) if self.results else "pass"
        ids = [w[2:].split(":")[0] for w in task.prompt.splitlines() if w.startswith("- AC")]
        said = {"checks": [{"id": i, "result": result, "how": "I saw it"} for i in ids]}
        said |= {"defects": self.defects}  # type: ignore[dict-item]
        return Done(QA, Reply(Outcome.OK, json.dumps(said)), task.logs or Path())


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with Board.open(tmp_path / "b.db") as board:
        made = World(tmp_path, board)
        made.loop.forge = None
        yield made


def team(world: World, *profiles: QaProfile) -> QaTeam:
    made = QaTeam(*profiles)
    world.team = world.loop.crew = made
    return made


def proved_by(method: Method, name: str) -> dict[str, object]:
    return {"criteria": (Criterion("AC1", "It works.", Proof(method, name)),)}


def test_qa_tries_the_product_before_the_merge(world: World) -> None:
    testers = team(world, SMOKE)
    n = world.add(1, **proved_by(Method.QA, "smoke"))
    world.run()
    assert world.board.ticket(n).state is State.DONE
    assert len(testers.tried) == 1
    assert "I saw it" in testers.prompts[-1]  # the reviewer sees it
    assert "left-by-qa.txt" not in [p.name for p in world.work.main.iterdir()]


def test_what_qa_finds_broken_is_repaired_and_tried_again(world: World) -> None:
    testers = team(world, SMOKE)
    testers.results = ["fail"]
    n = world.add(1, **proved_by(Method.QA, "smoke"))
    world.run()
    assert world.board.ticket(n).state is State.DONE
    assert len(testers.tried) == 2
    assert "AC1: fail, I saw it" in testers.prompts[1]  # the developer sees it


def test_a_command_proves_only_with_tests_that_ran(world: World) -> None:
    team(world, SUITE)
    outputs = {"make test": "ok", "make suite": "Executed 12 tests, with 0 failures"}
    world.loop.check = lambda commands, *_: Checked(Ci.GREEN, outputs[commands[0]])
    good = world.add(1, **proved_by(Method.QA, "suite"))
    world.run()
    assert world.board.ticket(good).state is State.DONE
    outputs["make suite"] = "nothing to do"
    empty = world.add(2, **proved_by(Method.QA, "suite"))
    world.run()
    assert world.board.ticket(empty).state is not State.DONE


def test_a_profile_nobody_can_run_waits(world: World) -> None:
    n = world.add(1, **proved_by(Method.QA, "phone"))
    world.run()
    assert world.board.ticket(n).state is State.CHECKING
    assert "nobody can run the QA profile phone" in world.loop.why(n)


def test_other_faults_become_ideas_and_not_work(world: World) -> None:
    testers = team(world, SMOKE)
    testers.defects = ["It says 1 days ago\nRun it with one day."]
    n = world.add(1, **proved_by(Method.QA, "smoke"))
    world.run()
    assert [t.state for t in world.board.tickets().values()] == [State.DONE, State.IDEA]
    assert world.board.ticket(2).discovered_from == n
    assert collect(world.board, 0).found == [(2, "It says 1 days ago")]


@pytest.mark.parametrize(("result", "bugs"), [("pass", 0), ("fail", 1), ("blocked", 0)])
def test_after_the_merge(world: World, result: str, bugs: int) -> None:
    testers = team(world, SMOKE)
    testers.results = [result]
    n = world.add(1, **proved_by(Method.AFTER_MERGE, "smoke"))
    world.loop.round()
    while world.board.ticket(n).state is not State.DONE:
        world.loop.round()
    found = [t for t in world.board.tickets().values() if t.discovered_from == n]
    assert [(t.state, t.kind.value) for t in found] == [(State.SHAPING, "bug")] * bugs
    assert len(collect(world.board, 0).unproven) == (result != "pass")


def test_a_ci_job_on_the_merge_commit_is_proof_enough(world: World) -> None:
    world.loop.forge = world.pulls()
    testers = team(world)
    n = world.add(1, **proved_by(Method.AFTER_MERGE, "test"))
    world.run()
    assert world.board.ticket(n).state is State.DONE
    assert testers.tried == []
    assert collect(world.board, 0).unproven == []


def test_what_test_tools_print() -> None:
    lines = ["Ran 7 tests in 0.1s", "=== 12 passed in 3s ===", "Tests run: 5, Failures: 0", "done"]
    assert [answers.count_tests(x) for x in lines] == [7, 12, 5, 0]


def test_an_answer_that_leaves_something_out_does_not_count() -> None:
    text = json.dumps({"checks": [{"id": "AC1", "result": "pass", "how": "seen"}]})
    assert answers.read_tried(text, ["AC1"]).result is QaResult.PASS
    with pytest.raises(answers.BadAnswerError, match="says nothing about AC2"):
        answers.read_tried(text, ["AC1", "AC2"])
