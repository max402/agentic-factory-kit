"""Only what was judged gets merged, nobody judges their own work, and nothing repeats for ever."""

import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.domain.lifecycle import Role, State
from afk.domain.staffing import Candidate
from afk.domain.tickets import Lane, Ticket
from afk.engine import owner
from afk.engine.answers import BadAnswerError, Part, count_tests, last_object
from afk.engine.crew import Done, Task
from afk.providers.tool import Outcome, Reply
from afk.workspace.git import RemoteAwayError, Workspace
from tests.engine.test_loop import ticket
from tests.engine.test_pulls import World
from tests.workspace.test_git import git

DEV = Candidate("dev", "small", 1)
type Start = Callable[[Task, Callable[[], None]], Done]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with Board.open(tmp_path / "b.db") as board:
        yield World(tmp_path, board)


def around(world: World, change: Callable[[Task, Start], Done]) -> None:
    """Puts something between the loop and its agents."""
    start = world.team.start

    def changed(task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        picked()
        return change(task, start)

    world.team.start = changed  # type: ignore[method-assign]


def fail_push(monkeypatch: pytest.MonkeyPatch, which: int) -> None:
    push, count = Workspace.push, [0]

    def bad(self: Workspace, ticket: int) -> None:
        count[0] += 1
        if count[0] == which:
            raise RemoteAwayError("git push: could not resolve host")
        push(self, ticket)

    monkeypatch.setattr(Workspace, "push", bad)


def doubt(done: Done, word: str) -> Done:
    answer = json.loads(done.reply.text) | {"can_be_undone": word}
    return replace(done, reply=replace(done.reply, text=json.dumps(answer)))


def on(world: World, what: str) -> str:
    return world.github.git("show", what)


def test_what_a_failed_repair_has_left_is_not_judged(world: World) -> None:
    n = world.add(1)
    world.team.refuse = 1
    read = []

    def agents(task: Task, start: Start) -> Done:
        if task.role is Role.DEV and world.github.pulls:
            (task.folder / f"{n}.txt").write_text("FIXED\n")
            return Done(DEV, Reply(Outcome.FAILED), task.logs or Path())
        if task.role is Role.REVIEWER:
            read.append((task.folder / f"{n}.txt").read_text().strip())
        return start(task, lambda: None)

    around(world, agents)
    world.run()
    assert set(read) == {"try 1"}
    assert list((world.work.main.parent / "runs").rglob("left-over.patch"))


def test_a_later_yes_does_not_take_back_an_earlier_doubt(world: World) -> None:
    n = world.add(1)
    world.team.refuse = 1
    words = iter(["no"])

    def agents(task: Task, start: Start) -> Done:
        done = start(task, lambda: None)
        return doubt(done, next(words, "yes")) if task.role is Role.REVIEWER else done

    around(world, agents)
    world.run()
    assert [d.state for d in world.board.decisions()] == ["waiting"]
    assert world.board.ticket(n).state is not State.DONE


def test_a_pull_request_merged_by_hand_does_not_swallow_the_repair(world: World) -> None:
    n = world.add(1)
    world.team.refuse = 1

    def agents(task: Task, start: Start) -> Done:
        if task.role is Role.DEV and len(world.github.pulls) == 1:
            world.github.protected = False
            sha = world.github.git("rev-parse", f"refs/heads/afk/{n}")
            if not world.github.pulls[0]["merged"]:
                world.github.merge("1", {"sha": sha, "commit_title": "by hand"})
            world.github.protected = True
        return start(task, lambda: None)

    around(world, agents)
    world.run()
    assert world.board.ticket(n).state is State.DONE
    assert on(world, f"main:{n}.txt") != "try 1"
    assert [p["merged"] for p in world.github.pulls] == [True, True]


def test_a_failed_push_forgets_neither_the_author_nor_the_doubt(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    n = world.add(1)
    fail_push(monkeypatch, 1)
    authors = []

    def agents(task: Task, start: Start) -> Done:
        if task.role is Role.REVIEWER:
            authors.append([a.name for a in task.authors])
        done = start(task, lambda: None)
        return doubt(done, "no") if task.role is Role.DEV else done

    around(world, agents)
    world.run()
    assert authors == [[DEV.name]]
    assert [d.state for d in world.board.decisions()] == ["waiting"]
    assert world.board.ticket(n).state is not State.DONE


@pytest.mark.parametrize("which", [2, 3])
def test_a_push_that_fails_while_the_base_moves_is_repeated(
    world: World, monkeypatch: pytest.MonkeyPatch, which: int
) -> None:
    n = world.add(1)
    fail_push(monkeypatch, which)
    main, moved = world.work.main, [False]

    def agents(task: Task, start: Start) -> Done:
        if task.role is Role.REVIEWER and not moved[0]:
            moved[0] = True
            git(main, "pull", "-q", "origin", "main")
            (main / "other.txt").write_text("x\n")
            git(main, "add", "other.txt")
            git(main, "commit", "-qm", "Other")
            git(main, "push", "-q", "origin", "HEAD:main")
        return start(task, lambda: None)

    around(world, agents)
    world.run()
    assert world.board.ticket(n).state is State.DONE


def test_a_review_that_never_answers_puts_the_ticket_aside(world: World) -> None:
    n = world.add(1)
    asked = []

    def agents(task: Task, start: Start) -> Done:
        done = start(task, lambda: None)
        if task.role is not Role.REVIEWER:
            return done
        asked.append(task.prompt)
        return replace(done, reply=replace(done.reply, text="Looks good to me."))

    around(world, agents)
    world.run()
    assert world.board.ticket(n).state is State.PARKED
    assert len(asked) == 6
    assert "could not be used" not in asked[0]
    assert "could not be used" in asked[1]


def test_waiting_gets_longer_also_after_real_runs(world: World) -> None:
    n = world.add(1)
    begun = []

    def agents(task: Task, start: Start) -> Done:
        if task.role is not Role.DEV:
            return start(task, lambda: None)
        begun.append(world.now)
        return Done(DEV, Reply(Outcome.UNAVAILABLE, "", "503"), task.logs or Path())

    around(world, agents)
    for _ in range(12):
        if not world.loop.round():
            world.now = world.board.steps()[n].not_before
    gaps = [b - a for a, b in pairwise(begun)]
    assert gaps == sorted(gaps)
    assert gaps[-1] > gaps[0]


def test_a_checkout_that_cannot_be_deleted_stops_nobody(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def bad(_: Workspace, __: int) -> bool:
        raise OSError("not empty")

    monkeypatch.setattr(Workspace, "remove", bad)
    one, two = world.add(1), world.add(2)
    world.run()
    assert {world.board.ticket(x).state for x in (one, two)} == {State.DONE}


def test_a_stranger_on_the_branch_does_not_hold_the_ticket_without_a_word(world: World) -> None:
    n = world.add(1)

    def agents(task: Task, start: Start) -> Done:
        done, main = start(task, lambda: None), world.work.main
        if task.role is Role.REVIEWER:
            git(main, "fetch", "-q", "origin", f"afk/{n}")
            git(main, "checkout", "-q", "--detach", "FETCH_HEAD")
            (main / "fix.txt").write_text("small fix\n")
            git(main, "add", "fix.txt")
            git(main, "commit", "-qm", "small fix")
            git(main, "push", "-q", "origin", f"HEAD:refs/heads/afk/{n}")
        return done

    around(world, agents)
    world.run()
    assert world.board.ticket(n).state is State.PARKED
    assert "merge" in world.board.events(n)[-1].why


def test_a_review_may_not_put_off_what_is_proven_before_the_merge(world: World) -> None:
    n = world.add(1)

    def agents(task: Task, start: Start) -> Done:
        done = start(task, lambda: None)
        if task.role is not Role.REVIEWER:
            return done
        answer = json.loads(done.reply.text)
        answer["criteria"][0]["status"] = "after_merge"
        return replace(done, reply=replace(done.reply, text=json.dumps(answer)))

    around(world, agents)
    world.run()
    assert world.board.ticket(n).state is State.PARKED


def test_an_answer_that_is_cut_off_is_not_replaced_by_its_draft() -> None:
    draft = '{"approved": true, "findings": [], "can_be_undone": "yes"}'
    assert last_object(f"{draft}\nThat is all, see {{x}} in the file.")["approved"]
    for cut in ('{"approved": false, "findings": ["it deletes', '{"approved": false,'):
        with pytest.raises(BadAnswerError, match="cut off"):
            last_object(f"{draft}\nNo, wait:\n{cut}")


def test_checks_count_as_tests() -> None:
    assert count_tests("scenario: result=pass checks=12\nsmoke passed") == 12


def test_a_checkout_that_was_never_finished_is_made_again(world: World) -> None:
    work, git_folder = world.work, world.work.main / ".git" / "worktrees" / "7"
    path = work.prepare(7)
    (path / "a.txt").unlink()
    (git_folder / "locked").write_text("initializing")
    assert (work.prepare(7) / "a.txt").exists()
    (path / "mine.txt").write_text("work")
    (git_folder / "locked").write_text("the owner locked it")
    assert (work.prepare(7) / "mine.txt").exists()


def test_the_parts_of_a_ticket_wait_for_what_it_waited_for(world: World) -> None:
    first = world.board.add(Ticket(0, "First", state=State.PARKED), "me")
    big = Ticket(0, "Big", blocked_by=frozenset({first}), state=State.SHAPING)
    n = world.board.add(big, "me")
    parts = [Part("a", "I want a", (), ()), Part("b", "I want b", (0,), ())]
    world.loop._split(world.board.ticket(n), "me", parts, "too big")  # noqa: SLF001
    made = [t for t in world.board.tickets().values() if t.part_of == n]
    assert [first in t.blocked_by for t in made] == [True, True]
    assert made[0].number in made[1].blocked_by


def test_a_decision_knows_what_the_architect_has_asked_for(world: World) -> None:
    n = world.board.add(ticket(1, lane=Lane.STANDARD), "me")
    asked = []

    def agents(task: Task, start: Start) -> Done:
        done = start(task, lambda: None)
        answer = {}
        if task.role is Role.ARCHITECT:
            answer = {"approved": False, "findings": ["Remove the compiled files."]}
        if task.role is Role.ANALYST:
            asked.append(task.prompt)
            answer = {"choice": "drop", "why": "w"}
        if not answer:
            return done
        text = json.dumps(answer | {"can_be_undone": "yes"})
        return replace(done, reply=replace(done.reply, text=text))

    world.team.project = replace(world.team.project, architect_on_standard=True)
    around(world, agents)
    world.run()
    assert "## What was asked for last\n\n- Remove the compiled files." in asked[0]
    assert world.board.ticket(n).state is State.CANCELLED


def test_a_ticket_that_is_taken_up_again_gets_a_new_round(world: World) -> None:
    n, fails = world.add(1), [True]

    def agents(task: Task, start: Start) -> Done:
        if task.role in {Role.DEV, Role.SENIOR_DEV} and fails[0]:
            return Done(DEV, Reply(Outcome.OK, '{"can_be_undone": "yes"}'), task.logs or Path())
        done = start(task, lambda: None)
        if task.role is not Role.ANALYST:
            return done
        text = json.dumps({"choice": "go_on", "why": "w"})
        return replace(done, reply=replace(done.reply, text=text))

    around(world, agents)
    world.run()
    assert world.board.ticket(n).state is State.PARKED
    fails[0] = False
    owner.move(world.board, n, State.READY, "owner")
    world.run()
    assert world.board.ticket(n).state is State.DONE


def test_a_reviewed_ticket_can_be_taken_up_again(world: World) -> None:
    n, answers = world.add(1), [False]

    def agents(task: Task, start: Start) -> Done:
        done = start(task, lambda: None)
        if task.role is Role.REVIEWER and not answers[0]:
            return replace(done, reply=replace(done.reply, text="Looks good."))
        return done

    around(world, agents)
    world.run()
    assert world.board.ticket(n).state is State.PARKED
    answers[0] = True
    owner.move(world.board, n, State.READY, "owner")
    world.run()
    assert world.board.ticket(n).state is State.DONE
