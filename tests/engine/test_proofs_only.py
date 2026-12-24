"""The mode that adds missing proofs to imported tickets and does nothing else."""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.domain.lifecycle import Role, State
from afk.domain.tickets import Criterion, Method, Proof, Ticket
from afk.engine.answers import BadAnswerError, NoProofError, read_proofs
from afk.engine.crew import Done, Task
from afk.engine.loop import UNPROVABLE
from afk.providers.tool import Outcome, Reply
from tests.engine.test_loop import DEV, Outside, board, loop_for, luck_of, ticket

__all__ = ["board"]

BARE = (Criterion("AC1", "1 is one."), Criterion("AC2", "2 is two."))
GOOD = {"proofs": [{"id": f"AC{n}", "method": "ci", "name": f"test_{n}"} for n in (1, 2)]}


class Analyst(Outside):
    said: list[object]
    asked: list[Task]

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        picked()
        self.asked.append(task)
        return Done(DEV, Reply(Outcome.OK, json.dumps(self.said.pop(0))), Path())


def work(board: Board, tmp_path: Path, *said: object) -> Analyst:
    outside = Analyst(luck_of(1))
    outside.said, outside.asked = list(said), []
    loop = loop_for(board, outside, tmp_path)
    loop.only_proofs = True
    for _ in range(9):
        loop.round()
    return outside


def bare(n: int, **more: object) -> Ticket:
    return ticket(n, state=State.SHAPING, criteria=BARE, **more)


def test_it_adds_proofs_keeps_every_word_and_builds_nothing(board: Board, tmp_path: Path) -> None:
    ready = board.add(ticket(1), "me")
    n = board.add(bare(2, blocked_by=frozenset({ready})), "me")
    before = board.ticket(n)
    outside = work(board, tmp_path, GOOD)
    after = board.ticket(n)
    assert [c.proof for c in after.criteria] == [Proof(Method.CI, f"test_{i}") for i in (1, 2)]
    assert replace(after, criteria=BARE, state=before.state) == before
    assert (after.state, board.ticket(ready).state) == (State.READY, State.READY)
    assert [t.role for t in outside.asked] == [Role.ANALYST]
    assert outside.merges == []


def test_a_ticket_that_lacks_more_is_left_alone(board: Board, tmp_path: Path) -> None:
    n = board.add(bare(1, story=""), "me")
    assert work(board, tmp_path).asked == []
    assert board.ticket(n).state is State.SHAPING


def test_what_cannot_be_proven_stays_as_it_is_and_is_asked_once(
    board: Board, tmp_path: Path
) -> None:
    n = board.add(bare(1), "me")
    outside = work(board, tmp_path, {"proofs": [], "cannot": {"AC2": "it is a matter of taste"}})
    assert len(outside.asked) == 1
    assert (board.ticket(n).state, board.ticket(n).criteria) == (State.SHAPING, BARE)
    last = [e for e in board.events(n) if e.what == UNPROVABLE]
    assert [e.why for e in last] == ["AC2: it is a matter of taste"]


def test_a_wrong_proof_is_asked_again_with_the_reason(board: Board, tmp_path: Path) -> None:
    n = board.add(bare(1), "me")
    file = {"proofs": [{**p, "name": "tests/a.py"} for p in GOOD["proofs"]]}
    outside = work(board, tmp_path, file, GOOD)
    assert "is a file; name the test case" in outside.asked[1].prompt
    assert board.ticket(n).state is State.READY


def test_after_three_wrong_answers_nothing_has_changed(board: Board, tmp_path: Path) -> None:
    n = board.add(bare(1), "me")
    assert len(work(board, tmp_path, {}, {}, {}, {}).asked) == 3
    assert (board.ticket(n).state, board.ticket(n).criteria) == (State.SHAPING, BARE)
    assert board.steps() == {}


def test_read_proofs() -> None:
    has = Criterion("AC3", "3 is three.", Proof(Method.DIFF))
    got = read_proofs(json.dumps(GOOD), (*BARE, has))
    assert [c.text for c in got] == ["1 is one.", "2 is two.", "3 is three."]
    assert got[2].proof == Proof(Method.DIFF)
    for bad in ({}, {"proofs": GOOD["proofs"][:1]}, {"proofs": [{"id": "AC1", "method": "x"}]}):
        with pytest.raises(BadAnswerError):
            read_proofs(json.dumps(bad), BARE)
    with pytest.raises(NoProofError, match="AC1: no"):
        read_proofs(json.dumps({"cannot": {"AC1": "no"}}), BARE)
