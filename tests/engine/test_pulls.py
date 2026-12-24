"""The loop with real git and a made-up GitHub."""

import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.domain.history import Ci
from afk.domain.lifecycle import Role, State
from afk.domain.tickets import Lane
from afk.domain.undo import Place
from afk.engine import owner
from afk.engine.checks import Checked
from afk.engine.crew import Done, Task
from afk.engine.loop import Loop
from afk.forge.pulls import Pulls
from afk.providers.tool import Outcome, Reply
from tests.engine.test_loop import DEV, PROJECT, SENIOR, Killed, luck_of, ticket
from tests.github import FakeGithub
from tests.workspace.test_git import git, practice


def write(path: Path, n: int) -> None:
    (path / f"{path.name}.txt").write_text(f"try {n}\n", encoding="utf-8")


class Team:
    """Agents that really change files."""

    project = PROJECT

    def __init__(self) -> None:
        self.refuse = 0  # so many reviews ask for changes
        self.files: Callable[[Path, int], None] = write
        self.prompts: list[str] = []
        self.analyst: Callable[[Task], dict[str, object]] = lambda _: {}

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        picked()
        self.prompts.append(task.prompt)
        answer: dict[str, object] = {"can_be_undone": "yes"}
        if task.role in {Role.DEV, Role.SENIOR_DEV}:
            self.files(task.folder, len(self.prompts))
        elif task.role is Role.ARCHITECT:
            answer |= {"approved": True}
        elif task.role is Role.ANALYST:
            answer = self.analyst(task)
        else:
            bad = self.refuse > 0
            self.refuse -= 1
            known = "- C1:" in task.prompt
            state = "open" if bad else "resolved"
            cause = {"cause": "C1", "state": state, "blocking": True, "text": "it is wrong"}
            status = "fail" if bad else "pass"
            answer |= {
                "criteria": [{"id": "AC1", "status": status, "evidence": "a:1"}],
                "findings": [cause] if bad or known else [],
            }
        agent = SENIOR if task.role is not Role.DEV else DEV
        return Done(agent, Reply(Outcome.OK, json.dumps(answer)), task.logs or Path())


class World:
    def __init__(self, folder: Path, board: Board) -> None:
        self.board, self.now, self.team = board, 0.0, Team()
        self.work = practice(folder)
        self.github = FakeGithub(folder / "origin.git")
        self.loop = Loop(
            board, self.team, self.work, folder / "runs",
            lambda *_: Checked(Ci.GREEN, "own checks passed"),
            Place(public=False), clock=lambda: self.now, say=lambda _: None,
            forge=self.pulls(),
        )  # fmt: skip

    def pulls(self) -> Pulls:
        writer, reviewer = self.github.as_app("writer"), self.github.as_app("reviewer")
        return Pulls("someone/shop", "main", writer, reviewer, lambda: self.now)

    def add(self, n: int, **more: object) -> int:
        return self.board.add(ticket(n, **more), "me")

    def run(self, rounds: int = 300) -> None:
        for _ in range(rounds):
            if self.loop.round():
                continue
            waits = [s.not_before for s in self.board.steps().values() if s.not_before > self.now]
            if not waits:
                return
            self.now = min(waits)
        raise AssertionError([self.loop.why(n) for n in self.board.tickets()])

    def merged_in_base(self) -> list[str]:
        shown = git(self.work.main, "log", "--first-parent", "--format=%s", "origin/main")
        return shown.splitlines()[:-1][::-1]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with Board.open(tmp_path / "b.db") as board:
        yield World(tmp_path, board)


def events(world: World) -> list[str]:
    return [r["event"] for r in world.github.reviews]


def test_from_ready_to_merged(world: World) -> None:
    n = world.add(1, lane=Lane.STANDARD)
    world.run()
    assert world.board.ticket(n).state is State.DONE
    (pull,) = world.github.pulls
    assert (pull["title"], pull["by"], pull["merged"]) == ("Change 1", "writer", True)
    assert "As a buyer I want it." in pull["body"]
    assert events(world) == ["APPROVE", "APPROVE"]  # the reviewer and the architect
    assert world.merged_in_base() == ["SHOP-1: Change 1 (#1)"]
    assert not world.work.path(n).exists()
    assert "own checks passed\nci: success" in world.team.prompts[1]


def test_red_ci_goes_to_the_developer_with_its_log(world: World) -> None:
    n = world.add(1)
    world.github.results = ["failure", "success"]
    world.run()
    assert world.board.ticket(n).state is State.DONE
    assert "test_one failed\n1 != 2" in world.team.prompts[1]


def test_ci_that_broke_down_is_run_again_and_costs_no_repair(world: World) -> None:
    n = world.add(1)
    world.github.results = ["cancelled"]
    world.run()
    assert world.board.ticket(n).state is State.DONE
    assert len(world.team.prompts) == 2
    assert [w[2] for w in world.github.writes if "rerun" in w[2]] == [
        "/actions/runs/1/rerun-failed-jobs"
    ]


def test_a_repository_without_ci(world: World) -> None:
    n = world.add(1)
    world.github.workflows = 0
    world.run()
    assert world.board.ticket(n).state is State.DONE


def test_a_request_for_changes_is_shown_and_answered(world: World) -> None:
    n = world.add(1)
    world.team.refuse = 1
    world.run()
    assert world.board.ticket(n).state is State.DONE
    assert events(world) == ["REQUEST_CHANGES", "APPROVE"]
    assert "it is wrong" in world.github.reviews[0]["body"]


def test_the_base_moves_while_others_are_merged(world: World) -> None:
    numbers = [world.add(n) for n in range(1, 5)]
    world.run()
    assert {world.board.ticket(n).state for n in numbers} == {State.DONE}
    assert len(world.merged_in_base()) == 4
    last = {r["pull"]: r for r in world.github.reviews}
    assert "newest base branch" in last[4]["body"]


@pytest.mark.parametrize("what", ["open", "review", "merge"])
def test_an_answer_that_got_lost_makes_nothing_happen_twice(world: World, what: str) -> None:
    n = world.add(1)
    world.github.lose = {what}
    world.run()
    assert world.board.ticket(n).state is State.DONE
    assert max(Counter(world.github.writes).values()) == 1
    assert len(world.merged_in_base()) == 1


@pytest.mark.parametrize("seed", range(2))
def test_dying_at_any_write_repeats_nothing(world: World, seed: int) -> None:
    numbers = [world.add(n) for n in range(1, 6)]
    luck = luck_of(seed)
    deaths = 0

    def die() -> None:
        nonlocal deaths
        if luck.random() < 0.3:
            deaths += 1
            raise Killed

    world.github.die = die
    world.team.refuse = 2
    while True:
        try:
            world.run()
            break
        except Killed:
            world.loop = replace(world.loop, running={}, _checked={}, _no_place=set())
            world.loop.recover()
    assert deaths > 3
    assert {world.board.ticket(n).state for n in numbers} == {State.DONE}
    assert len(world.merged_in_base()) == 5
    assert len(world.github.pulls) == 5
    said = [(r["pull"], r["body"].rpartition("<!--")[2]) for r in world.github.reviews]
    assert len(said) == len(set(said))


def test_a_yes_still_counts_after_other_merges(world: World) -> None:
    risky = world.add(1, priority=ticket(1).priority)
    plain = world.team.files

    def files(path: Path, n: int) -> None:
        if path.name == str(risky):
            (path / "migrations").mkdir(exist_ok=True)
            (path / "migrations/1.sql").write_text("DROP TABLE a;\n", encoding="utf-8")
        else:
            plain(path, n)

    world.team.files = files
    world.run()
    (asked,) = world.board.decisions()
    world.add(2)
    world.run()
    (again,) = world.board.decisions()  # the same question, now for the newest commit
    assert (again.number, again.state) == (asked.number, "waiting")
    assert again.commit != asked.commit
    assert world.board.ticket(risky).state is not State.DONE
    owner.approve(world.board, again.number, "yes")
    world.run()
    assert world.board.ticket(risky).state is State.DONE


def test_private_texts_are_held_back(world: World) -> None:
    world.add(1, story="Look into /home/jane/secret for the reason.")
    world.run()
    (pull,) = world.github.pulls
    assert "jane" not in pull["title"] + pull["body"]
    assert "held back" in pull["body"]


def test_a_conflict_before_ci_has_started_is_settled(world: World) -> None:
    """Seen for real: GitHub starts no CI for such a pull request, so afk waited forever."""
    main, conflicts = world.work.main, []

    def files(path: Path, n: int) -> None:
        shared = path / "shared.txt"
        if shared.exists():
            conflicts.append("<<<<<<<" in shared.read_text(encoding="utf-8"))
        shared.write_text(f"mine {n}\n", encoding="utf-8")
        if n == 1:  # while the developer works, somebody else merges
            (main / "shared.txt").write_text("another\n", encoding="utf-8")
            git(main, "add", "shared.txt")
            git(main, "commit", "-qm", "Another")
            git(main, "push", "-q", "origin", "HEAD:main")

    world.team.files = files
    n = world.add(1)
    world.run()
    assert world.board.ticket(n).state is State.DONE
    assert conflicts == [True]
    assert world.now < 600
    assert len(world.github.pulls) == 1
