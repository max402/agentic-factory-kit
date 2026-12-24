"""A red base branch, dropped tickets, stuck tickets that are split, and changed decisions."""

from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from afk.board.form import to_data
from afk.board.store import Board, Decision, Link
from afk.domain.history import Worked, add_up
from afk.domain.lifecycle import FINISHED, State
from afk.domain.tickets import Kind, Priority
from afk.engine import owner
from afk.engine.answers import SHAPED
from afk.engine.crew import Task
from tests.engine.test_loop import Killed, luck_of, ticket
from tests.engine.test_pulls import World, write
from tests.workspace.test_git import git


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with Board.open(tmp_path / "b.db") as board:
        world = World(tmp_path, board)
        world.team.analyst = work_out
        yield world


def work_out(_: Task) -> dict[str, object]:
    shaped = to_data(ticket(9))
    return {name: shaped[name] for name in SHAPED} | {"decisions": []}


def break_main(world: World) -> None:
    main = world.work.main
    git(main, "pull", "-q", "--rebase", "origin", "main")
    (main / "broken.txt").write_text("x\n", encoding="utf-8")
    git(main, "add", "broken.txt")
    git(main, "commit", "-qm", "Break it")
    git(main, "push", "-q", "origin", "HEAD:main")
    world.github.by_files = True
    world.github.pushed(git(main, "rev-parse", "HEAD"))


def repairs(world: World, useful: int = 1) -> Callable[[Path, int], None]:
    """The first repair that is `useful` takes the broken file away."""
    seen: list[str] = []

    def files(path: Path, n: int) -> None:
        write(path, n)
        if "The checks of main fail" in world.team.prompts[-1]:
            seen.append(path.name)
            if len(set(seen)) >= useful:
                (path / "broken.txt").unlink(missing_ok=True)

    return files


def bugs(world: World) -> list[int]:
    return [n for n, t in world.board.tickets().items() if t.kind is Kind.BUG]


def test_a_red_base_branch_gets_one_ticket_and_the_others_wait(world: World) -> None:
    numbers = [world.add(n) for n in (1, 2)]
    break_main(world)
    world.team.files = repairs(world)
    world.run()
    (bug,) = bugs(world)
    assert world.board.ticket(bug).priority is Priority.P0
    assert any("What CI says" in p and "test_one failed" in p for p in world.team.prompts)
    assert {world.board.ticket(n).state for n in (*numbers, bug)} == {State.DONE}
    assert world.merged_in_base()[1].startswith(f"SHOP-{bug}: ")  # after the one that broke it
    for _ in range(3):
        world.now += 61
        world.run()
    assert world.loop.base.bugs() == []
    # Nobody had to repair a change that was fine.
    assert [add_up(world.board.history(n)).repairs_before_review for n in numbers] == [0, 0]


def test_a_repair_that_does_not_help_gets_another_one_but_not_for_ever(world: World) -> None:
    break_main(world)
    world.team.files = repairs(world, useful=99)
    world.github.protected = False
    # CI of the pull requests is green, so the useless repairs do get merged.
    world.github.run_list = pull_requests_pass(world)  # type: ignore[method-assign]
    for _ in range(12):  # it looks once a minute, as long as it runs
        world.run()
        world.now += 61
    states = [world.board.ticket(b).state for b in bugs(world)]
    assert states == [State.DONE, State.DONE, State.DONE, State.PARKED]
    n = world.add(1)
    world.run()
    assert world.board.ticket(n).state not in FINISHED
    assert "checks of main fail" in world.loop.why(n)
    # The owner says that it does not matter.
    world.board.move(bugs(world)[-1], State.CANCELLED, "owner")
    world.run()
    assert world.board.ticket(n).state is State.DONE
    assert len(bugs(world)) == 4


def pull_requests_pass(world: World) -> Callable[..., object]:
    real = type(world.github).run_list

    def listed(query: dict[str, list[str]], **more: object) -> object:
        verdict = world.github.verdict
        if "branch" not in query:
            world.github.verdict = lambda _: "success"  # type: ignore[assignment,method-assign]
        try:
            return real(world.github, query, **more)
        finally:
            world.github.verdict = verdict  # type: ignore[method-assign]

    return listed


def test_a_dropped_ticket_closes_its_pull_request_once(world: World) -> None:
    n = world.add(1)
    world.team.refuse = 9
    for _ in range(50):
        if world.github.reviews:
            break
        world.loop.round()
        world.now += 60
    world.board.move(n, State.CANCELLED, "owner")
    world.github.lose = {"close"}
    world.run()
    world.now += 1000
    world.run()
    assert [p["state"] for p in world.github.pulls] == ["closed"]
    assert [w[1] for w in world.github.writes].count("PATCH") == 1
    world.loop = replace(world.loop, _closed=set())  # afk starts again
    world.run()
    assert [w[1] for w in world.github.writes].count("PATCH") == 1


def test_a_stuck_ticket_is_split_and_its_parts_know_the_first_try(world: World) -> None:
    n = world.add(1)
    other = world.add(2, files=("src/1.py",))
    world.team.refuse = 99
    asked: list[str] = []

    def analyst(task: Task) -> dict[str, object]:
        if "dead end" not in task.prompt:
            return work_out(task)
        asked.append(task.prompt)
        world.team.refuse = 0
        part = {"title": "One", "story": "A buyer wants one.", "takes_over": ["AC1"]}
        parts = [part, {"title": "Two", "story": "A buyer wants two.", "after": [1]}]
        return {"choice": "split", "why": "it was two things", "answer": "", "parts": parts}

    world.team.analyst = analyst
    world.run()
    whole = world.board.ticket(n)
    parts = [t for t in world.board.tickets().values() if t.part_of == n]
    assert (whole.kind, whole.state) == (Kind.EPIC, State.DONE)
    assert [(p.title, p.state) for p in parts] == [("One", State.DONE), ("Two", State.DONE)]
    assert '"split"' in asked[0]
    commit = add_up(world.board.history(n)).commit
    built = [p for p in world.team.prompts if p.startswith("Build") and commit in p]
    assert len(built) == 2
    assert world.board.ticket(other).state is State.DONE
    assert [(p["branch"], p["merged"]) for p in world.github.pulls if not p["merged"]] == [
        (f"afk/{n}", False)
    ]
    assert next(p for p in world.github.pulls if p["branch"] == f"afk/{n}")["state"] == "closed"


def test_what_builds_on_a_changed_decision_waits_for_the_change(world: World) -> None:
    first = world.add(1)
    world.run()
    working, ready, later, apart = (world.add(n) for n in (2, 3, 4, 5))
    for n, waits_for in ((working, first), (ready, first), (later, ready)):
        world.board.link(n, Link.BLOCKED_BY, waits_for, "me")
    world.board.move(working, State.BUILDING, "me")
    world.board.happened(working, "dev", Worked("abc"))
    world.board.move(working, State.CHECKING, "me")
    world.board.put_decision(Decision("How long are searches kept?", "90 days", "short", first))
    said = owner.change(world.board, 1, "one year")
    new = max(world.board.tickets())
    assert said == f"saved, ticket {new} changes it; {working}, {ready} wait for it"
    tickets = world.board.tickets()
    assert [new in tickets[n].blocked_by for n in (working, ready, later, apart)] == [
        True,
        True,
        False,
        False,
    ]
    assert "one year" in tickets[ready].details[-1].text
    assert add_up(world.board.history(working)).sent_back
    assert f"SHOP-{new}" in world.loop.why(working)


def test_a_change_does_not_wait_for_the_ticket_that_waits_for_it(world: World) -> None:
    first = world.add(1, files=("a.txt",))
    world.run()
    working = world.add(2, files=("a.txt",), blocked_by=frozenset({first}))
    world.board.move(working, State.BUILDING, "me")
    world.board.happened(working, "dev", Worked("abc"))
    world.board.move(working, State.CHECKING, "me")
    world.board.put_decision(Decision("How long are searches kept?", "90 days", "short", first))
    owner.change(world.board, 1, "one year")
    new = max(world.board.tickets())
    tickets = world.board.tickets()
    tickets[new] = replace(tickets[new], files=("a.txt",))
    assert world.loop._in_the_way(tickets[new], tickets) == []  # noqa: SLF001
    tickets[working] = replace(tickets[working], blocked_by=frozenset())
    assert world.loop._in_the_way(tickets[new], tickets) == [working]  # noqa: SLF001


def test_a_repair_of_the_base_branch_does_not_wait_for_what_waits_for_it(world: World) -> None:
    held = world.add(1, files=("a.txt",))
    break_main(world)
    world.team.files = repairs(world)
    shaped = work_out

    def same_files(task: Task) -> dict[str, object]:
        return shaped(task) | {"files": ["a.txt"]}

    world.team.analyst = same_files
    world.run()
    (bug,) = bugs(world)
    assert {world.board.ticket(n).state for n in (held, bug)} == {State.DONE}


def test_a_ticket_that_waited_for_the_whole_waits_for_a_change_of_a_part(world: World) -> None:
    epic = world.board.add(replace(ticket(1), kind=Kind.EPIC, state=State.SHAPING), "me")
    part = world.add(2, part_of=epic)
    after = world.add(3, blocked_by=frozenset({epic}))
    world.board.note(epic, "me", "split", "", {"parts": [part]})
    world.board.move(after, State.PARKED, "me")
    world.run()
    assert world.board.ticket(epic).state is State.DONE
    world.board.put_decision(Decision("Which colour?", "red", "plain", part))
    owner.change(world.board, 1, "blue")
    assert max(world.board.tickets()) in world.board.ticket(after).blocked_by


def test_a_dropped_ticket_is_taken_up_again_as_a_new_one(world: World) -> None:
    n = world.add(1)
    world.board.move(n, State.CANCELLED, "analyst")
    world.board.put_decision(Decision("Is it worth it?", "drop the ticket", "too much", n))
    assert "ticket 2" in owner.change(world.board, 1, "I do want it")
    again = world.board.ticket(2)
    assert (again.title, again.state, again.discovered_from) == ("Change 1", State.SHAPING, n)
    assert again.criteria == world.board.ticket(n).criteria
    world.run()
    assert world.board.ticket(2).state is State.DONE


@pytest.mark.parametrize("seed", range(3))
def test_dying_with_a_red_base_branch_makes_nothing_twice(world: World, seed: int) -> None:
    numbers = [world.add(n) for n in (1, 2, 3)]
    break_main(world)
    world.team.files = repairs(world)
    luck, deaths = luck_of(seed), 0

    def die() -> None:
        nonlocal deaths
        if luck.random() < 0.3:
            deaths += 1
            raise Killed

    world.github.die = die
    for _ in range(300):
        try:
            world.run()
            break
        except Killed:
            world.loop = replace(world.loop, running={}, _checked={}, _closing={}, _base_look=None)
            world.loop.recover()
    assert deaths
    assert len(bugs(world)) == 1
    assert {world.board.ticket(n).state for n in (*numbers, *bugs(world))} == {State.DONE}
    assert len(world.github.pulls) == 4
