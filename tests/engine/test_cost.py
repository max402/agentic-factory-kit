from pathlib import Path

from afk.board.store import Board
from afk.domain.lifecycle import Role, State
from afk.engine.cost import RAN, WASTED, cost_of, cost_words
from tests.engine.test_loop import Outside, board, luck_of, run, ticket

__all__ = ["board"]


def used(role: Role, read: int, cached: int | None = 0) -> dict[str, object]:
    return {"role": role.value, "tokens": [read, 10], "cached": cached, "seconds": 60}


def test_it_is_split_by_the_kind_of_work(board: Board) -> None:
    n = board.add(ticket(1), "me")
    board.note(n, "a", RAN, "", used(Role.DEV, 1000, 900))
    board.note(n, "b", RAN, "", used(Role.REVIEWER, 200))
    board.note(n, "b", WASTED, "no JSON", used(Role.REVIEWER, 50))
    board.note(n, "a", RAN, "", used(Role.DEV, 300, None))
    cost = cost_of(board)
    assert {k: s.read for k, s in cost.kinds.items()} == {
        "building": 1000, "reviewing": 200, "without a result": 50, "repairing": 300,
    }  # fmt: skip
    assert (cost.all.read, cost.all.runs, cost.agents["a"].read) == (1550, 4, 1300)
    text = cost_words(cost, str)
    assert "building" in text
    assert "90 %" in text
    assert "?" in text  # one run did not say how much was cached
    assert cost_of(board, "9999").all.runs == 0


def test_every_run_of_the_loop_counts(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1), "me")
    outside = Outside(luck_of(3), trouble=0.3)
    run(board, outside, tmp_path)
    assert board.ticket(n).state is State.DONE
    assert cost_of(board).finished == 1
    assert cost_of(board).all.runs >= 2
