"""afk works beside others on the same issues, and does nothing that they do already."""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.domain.lifecycle import State
from afk.forge.github import Issue
from afk.forge.sync import catch_up, import_issues, mark, plan_mirror
from tests.engine.test_pulls import World
from tests.forge.test_sync import BODY, LEVELS

PRICE = Issue(108, "Price", BODY, labels=frozenset({"small"}))
CLOSED = Issue(108, "Price", open=False, reason="COMPLETED")
IN_WORK = replace(PRICE, pulls=((112, "OPEN"),))


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with Board.open(tmp_path / "b.db") as board:
        yield World(tmp_path, board)


def state(world: World) -> State:
    return world.board.ticket(1).state


@pytest.mark.parametrize("pull", ["OPEN", "MERGED"])
def test_what_others_have_in_work_is_left_alone(world: World, pull: str) -> None:
    import_issues(world.board, [replace(PRICE, pulls=((112, pull),))], LEVELS)
    before = state(world)
    world.run()
    assert state(world) is before
    assert world.team.prompts == []
    assert world.github.pulls == []
    assert "others have it in work" in world.loop.why(1)


def test_what_others_have_closed_is_not_built_again(world: World) -> None:
    import_issues(world.board, [PRICE], LEVELS)
    world.board.edit(1, {"tasks": ("a note of the owner",)}, "owner")
    report = import_issues(world.board, [CLOSED], LEVELS)
    assert list(report.taken) == [1]
    assert report.conflicts == {}
    assert state(world) is State.DONE
    world.run()
    assert world.team.prompts == []


def test_the_loop_sees_what_others_begin_give_up_and_close(world: World) -> None:
    import_issues(world.board, [PRICE], LEVELS)
    assert catch_up(world.board, [PRICE]) == {}
    for issue, wanted in ((IN_WORK, State.CHECKING), (PRICE, State.READY), (CLOSED, State.DONE)):
        assert list(catch_up(world.board, [issue])) == [1]
        assert state(world) is wanted
        assert catch_up(world.board, [issue]) == {}


def test_what_afk_has_begun_is_put_aside_when_others_close_it(world: World) -> None:
    import_issues(world.board, [PRICE], LEVELS)
    for _ in range(3):
        world.loop.round()
    assert world.board.history(1)
    assert catch_up(world.board, [IN_WORK]) == {}  # the pull request is afk's own
    catch_up(world.board, [CLOSED])
    assert state(world) is State.PARKED
    assert catch_up(world.board, [CLOSED]) == {}


def test_the_pull_request_closes_the_issue_and_that_disturbs_nothing(world: World) -> None:
    import_issues(world.board, [PRICE], LEVELS)
    closed = []
    merged = world.loop._merged  # noqa: SLF001

    def then_look(n: int, commit: str) -> None:
        merged(n, commit)
        closed.append(catch_up(world.board, [CLOSED]))  # GitHub closes it with the merge

    world.loop._merged = then_look  # type: ignore[method-assign]  # noqa: SLF001
    world.run()
    assert (closed, state(world)) == ([{}], State.DONE)
    assert world.github.pulls[0]["body"].endswith("Closes #108")


def test_afks_own_copy_is_never_read_back(world: World) -> None:
    board = world.board
    import_issues(board, [PRICE], LEVELS)
    board.edit(1, {"tasks": ("more",)}, "me")
    (sending,) = plan_mirror(board, [PRICE], "SHOP").send
    body = f"{sending.shown.body}\n\n{mark('SHOP', 1, sending.shown)}"
    before = board.ticket(1)
    import_issues(board, [replace(PRICE, body=body), replace(PRICE, number=109, body=body)], LEVELS)
    assert board.tickets() == {1: before}
