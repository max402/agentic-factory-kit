"""Copying tickets to a made-up GitHub."""

import random
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.domain.lifecycle import State
from afk.domain.tickets import Kind, Ticket
from afk.forge.app import GithubAwayError
from afk.forge.issues import Copies, copy_now
from afk.forge.sync import MirrorPlan
from tests.github import FakeGithub


class Killed(BaseException):
    pass


class World:
    def __init__(self, board: Board, folder: Path) -> None:
        self.board, self.github = board, FakeGithub(folder)
        self.call = self.github.as_app("writer")

    def add(self, title: str, **more: object) -> int:
        n = self.board.add(Ticket(0, title, **more), "me")  # type: ignore[arg-type]
        self.board.move(n, State.SHAPING, "me")
        return n

    def copy(self) -> MirrorPlan:
        return copy_now(self.board, self.call, "someone/shop", "SHOP")

    def writes(self) -> int:
        return len(self.github.writes)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with Board.open(tmp_path / "b.db") as board:
        yield World(board, tmp_path)


def test_a_ticket_is_made_changed_and_closed(world: World) -> None:
    n = world.add("Price", story="A buyer sees it.", kind=Kind.EPIC)
    world.copy()
    (issue,) = world.github.issues
    assert (issue["title"], issue["labels"]) == ("Price", [{"name": "epic"}])
    assert "A buyer sees it." in issue["body"]
    issue["labels"].append({"name": "by-hand"})
    world.board.edit(n, {"title": "The price", "kind": Kind.FEATURE}, "me")
    world.copy()
    assert (issue["title"], issue["labels"]) == ("The price", [{"name": "by-hand"}])
    world.board.move(n, State.CANCELLED, "me")
    world.copy()
    assert (issue["state"], issue["state_reason"]) == ("closed", "not_planned")
    writes = world.writes()
    assert world.copy() == MirrorPlan()
    assert world.writes() == writes == 3


def test_ideas_and_private_texts_stay_here(world: World) -> None:
    world.board.add(Ticket(0, "An idea"), "me")
    world.add("Secret", story="It is in /home/somebody/x")
    world.copy()
    assert world.github.issues == []


def test_what_a_person_changed_is_not_overwritten(world: World) -> None:
    n = world.add("Price", story="one")
    world.copy()
    world.github.issues[0]["body"] += "\nMy own words"
    world.board.edit(n, {"story": "two"}, "me")
    assert world.copy().edited == [n]
    assert "My own words" in world.github.issues[0]["body"]


def test_a_stranger_cannot_get_an_issue_taken_over(world: World) -> None:
    n = world.add("Price", story="one")
    world.copy()
    copied = world.github.issues[0] | {"number": 1, "by": "stranger"}
    world.github.issues[:] = [copied]
    world.board.edit(n, {"story": "two"}, "me")
    with Board.open(world.github.origin / "other.db") as other:
        world.board = other
        world.add("Price", story="two")
        world.copy()
    assert [i["by"] for i in world.github.issues] == ["stranger", "writer"]
    assert "one" in world.github.issues[0]["body"]


@pytest.mark.parametrize("seed", range(5))
def test_dying_at_any_write_makes_nothing_twice(world: World, seed: int) -> None:
    luck, deaths = random.Random(seed), 0  # noqa: S311

    def die() -> None:
        nonlocal deaths
        if luck.random() < 0.3:
            deaths += 1
            raise Killed

    world.github.die = die
    numbers = [world.add(f"Ticket {n}", story="one") for n in range(6)]
    for change in (None, "story", "state"):
        for n in numbers if change else []:
            if change == "story":
                world.board.edit(n, {"story": "two"}, "me")
            else:
                world.board.move(n, State.CANCELLED, "me")
        for _ in range(200):
            try:
                plan = world.copy()
            except Killed:
                continue
            assert plan.edited == []
            if not plan.send:
                break
        else:
            raise AssertionError("it never ends")
    assert deaths
    assert len(world.github.issues) == 6
    assert all(i["state"] == "closed" and "two" in i["body"] for i in world.github.issues)


def test_a_lost_answer_makes_no_second_issue(world: World) -> None:
    world.add("Price", story="one")
    world.github.lose = {"new_issue"}
    with pytest.raises(GithubAwayError):
        world.copy()
    world.copy()
    assert len(world.github.issues) == 1


def test_beside_the_loop_it_never_waits_and_survives_trouble(world: World) -> None:
    world.add("Price", story="one")
    world.github.lose = {"new_issue"}
    said: list[str] = []
    now = [0.0]
    copies = Copies(world.board, world.call, "someone/shop", "SHOP", said.append, lambda: now[0])
    for _ in range(500):
        copies()
        if world.board.mirrors():
            break
        now[0] += 10
        time.sleep(0.005)
    assert len(world.github.issues) == 1
    assert "the answer got lost" in said[0]
