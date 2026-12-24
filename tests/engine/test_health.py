"""What goes wrong again and again is noticed by rules, judged once, and lessons are passed on."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.domain.lifecycle import Role, State
from afk.domain.staffing import Candidate
from afk.engine.answers import BadAnswerError
from afk.engine.cost import RAN, WASTED
from afk.engine.crew import Done, Task
from afk.engine.health import (
    HELPED,
    PROPOSED,
    Health,
    all_lessons,
    judge,
    lessons_for,
    propose,
    read_health,
)  # fmt: skip
from afk.engine.report import collect, words
from afk.engine.signals import signals
from afk.providers.tool import Outcome, Reply
from tests.engine.test_loop import Outside, board, luck_of, run, ticket

__all__ = ["board"]
FAR = 4e9  # after every clock of a test


class Doctor:
    """The analyst, with a prepared answer."""

    def __init__(self, answer: object) -> None:
        self.answer, self.prompts = answer, list[str]()

    def start(self, task: Task, picked: object = None) -> Done:  # noqa: ARG002
        self.prompts.append(task.prompt)
        agent = Candidate("a", "m", 2)
        return Done(agent, Reply(Outcome.OK, json.dumps(self.answer)), Path("x"))


class Look:
    def __init__(self, board: Board, answer: object, tmp_path: Path) -> None:
        self.now, self.doctor, self.told = 0.0, Doctor(answer), list[tuple[str, str]]()
        self.health = Health(board, self.doctor, tmp_path, tmp_path, lambda: self.now)
        self.where = "AFK-1"
        self.look()

    def look(self) -> list[str]:
        def improve(title: str, story: str) -> str:
            self.told.append((title, story))
            return self.where

        from concurrent.futures import Future  # noqa: PLC0415

        def beside(work: object) -> "Future[Done]":
            future: Future[Done] = Future()
            future.set_result(work())  # type: ignore[operator]
            return future

        self.now += 4 * 3600
        self.health.look(3, beside, improve)
        return self.health.look(3, beside, improve)


def sign(verdict: str, cause: str = "project") -> dict[str, object]:
    return {
        "signs": [
            {"number": 1, "cause": cause, "verdict": verdict, "why": "so", "title": "Fix it",
             "story": "It breaks."}
        ],
        "lessons": [],
    }  # fmt: skip


def fail(board: Board, number: int, times: int = 3) -> None:
    for i in range(times):
        board.note(number, "afk", "failed", f"review: no answer after {i} s in /tmp/{i}/x")


def test_the_same_trouble_is_one_sign_whatever_its_numbers(board: Board) -> None:
    n = board.add(ticket(1), "me")
    fail(board, n, 2)
    assert signals(board, 0, 0) == []
    fail(board, n)
    (found,) = signals(board, 0, 0)
    assert (found.count, found.tickets) == (5, (n,))


def test_a_fault_of_afk_itself_is_a_sign_at_once(board: Board) -> None:
    n = board.add(ticket(1), "me")
    board.note(n, "afk", "failed", "build: 'x'", {"trace": "KeyError: 'x'"})
    (found,) = signals(board, 0, 0)
    assert "KeyError" in found.evidence[0]


def test_what_is_unusual_is_a_sign(board: Board) -> None:
    numbers = [board.add(ticket(i, state=State.READY), "me") for i in range(1, 8)]

    def ran(n: int, read: int, seconds: int, what: str = RAN) -> None:
        detail = {"role": "dev", "tokens": [read, 1], "seconds": seconds}
        board.note(n, "a", what, "", detail)

    for n in numbers[:-1]:
        ran(n, 1000, 60)
        board.place(
            board.ticket(n).__class__(**{**vars(board.ticket(n)), "state": State.DONE}), "me", ""
        )
    ran(numbers[-1], 9000, 7200)
    kinds = {s.fingerprint.split(":")[0] for s in signals(board, 0, 0)}
    assert kinds == {"dear", "slow"}
    for _ in range(4):
        ran(numbers[-1], 1, 1, WASTED)
    board.move(numbers[-1], State.BUILDING, "me")
    kinds = {s.fingerprint.split(":")[0] for s in signals(board, 0, FAR)}
    assert kinds == {"dear", "slow", "no use", "stands"}


def test_nothing_new_asks_nobody(board: Board, tmp_path: Path) -> None:
    board.add(ticket(1), "me")
    look = Look(board, {}, tmp_path)
    look.look()
    assert look.doctor.prompts == []


def test_a_sign_is_judged_once_and_its_ticket_is_an_idea(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1), "me")
    fail(board, n)
    look = Look(board, sign("ticket"), tmp_path)
    assert "ticket 2" in look.look()[0]
    made = board.ticket(2)
    assert (made.title, made.state, made.discovered_from) == ("Fix it", State.IDEA, n)
    fail(board, n)
    assert look.look() == []  # its ticket is not done yet
    board.move(2, State.CANCELLED, "me")
    fail(board, n)
    assert look.look()  # it came back
    assert "Trouble that came up again" in words(collect(board, 0), str)


@pytest.mark.parametrize("back", [False, True])
def test_a_week_after_its_ticket_a_trouble_that_stayed_away_is_solved(
    board: Board, tmp_path: Path, back: bool
) -> None:
    n = board.add(ticket(1), "me")
    fail(board, n)
    look = Look(board, sign("ticket"), tmp_path)
    look.look()
    whole = ticket(2)
    fields = {n: getattr(whole, n) for n in ("story", "criteria", "out_of_scope", "size", "level")}
    board.edit(2, fields, "me")
    way = (State.SHAPING, State.READY, State.BUILDING, State.CHECKING, State.REVIEWING)
    for state in (*way, State.MERGING, State.VERIFYING, State.DONE):
        board.move(2, state, "me")
    if back:
        fail(board, n)
    look.now = datetime.now(UTC).timestamp() + 3 * 86400
    look.look()
    assert not board.noted(HELPED)
    look.now += 5 * 86400
    for _ in range(3):
        look.look()
    assert len(board.noted(HELPED)) == (0 if back else 1)


@pytest.mark.parametrize(("verdict", "asked"), [("ignore", 1), ("watch", 2)])
def test_what_is_watched_is_asked_again(
    board: Board, tmp_path: Path, verdict: str, asked: int
) -> None:
    n = board.add(ticket(1), "me")
    look = Look(board, sign(verdict), tmp_path)
    for _ in range(2):
        fail(board, n)
        look.look()
    assert len(look.doctor.prompts) == asked
    assert list(board.tickets()) == [n]


def test_a_fault_of_afk_goes_to_its_own_board(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1), "me")
    fail(board, n)
    look = Look(board, sign("ticket", "afk"), tmp_path)
    look.look()
    assert look.told == [("Fix it", "It breaks.")]
    assert list(board.tickets()) == [n]


def test_a_bad_answer_loses_no_sign(board: Board, tmp_path: Path) -> None:
    fail(board, board.add(ticket(1), "me"))
    look = Look(board, {"signs": []}, tmp_path)
    assert "came to nothing" in look.look()[0]
    look.doctor.answer = sign("ignore")
    assert "ignore" in look.look()[0]


def test_a_lesson_reaches_the_next_agent_only_when_it_is_kept(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1, files=("src/a.py",)), "me")
    answer = '{"summary": "", "lesson": "Run make first."}'
    propose(board, n, "dev", answer)
    propose(board, n, "dev", answer)  # the same again
    propose(board, n, "dev", '{"lesson": ""}')
    propose(board, n, "dev", "no JSON")
    assert len(board.noted(PROPOSED)) == 1
    assert lessons_for(board, board.ticket(n)) == []
    kept = {"number": 1, "keep": True, "text": "Run `make` first.", "files": ["src/*"]}
    Look(board, {"signs": [], "lessons": [kept]}, tmp_path).look()
    assert lessons_for(board, board.ticket(n)) == ["Run `make` first."]
    assert lessons_for(board, ticket(2, files=("docs/x.md",))) == []
    outside, prompts = Outside(luck_of(1)), list[str]()
    plain = outside.answer

    def start(task: Task) -> dict[str, object]:
        prompts.append(task.prompt)
        return plain(task)

    outside.answer = start  # type: ignore[method-assign]
    judge(board, 1, "owner", keep=False)
    assert lessons_for(board, board.ticket(n)) == []
    assert [x.kept for x in all_lessons(board)] == [False]
    run(board, outside, tmp_path)
    assert not any("have learned here" in p for p in prompts)


def test_an_answer_has_to_name_everything_once() -> None:
    bad: list[dict[str, object]] = [
        {"signs": []},
        sign("maybe"),
        sign("ticket") | {"lessons": [{"number": 1}]},
    ]
    for wrong in map(json.dumps, bad):
        with pytest.raises(BadAnswerError):
            read_health(wrong, 1, [])


def test_a_ticket_that_the_owner_finishes_first_stays_as_the_owner_wants_it(
    board: Board, tmp_path: Path
) -> None:
    n = board.add(ticket(1, state=State.SHAPING, criteria=()), "me")
    outside, plain = Outside(luck_of(1)), Outside.answer

    def answer(task: Task) -> dict[str, object]:
        if task.role is Role.ANALYST and board.ticket(n).state is State.SHAPING:
            board.edit(n, {"title": "Mine", "criteria": ticket(1).criteria}, "owner")
            board.move(n, State.READY, "owner")
        return plain(outside, task)

    outside.answer = answer  # type: ignore[method-assign]
    run(board, outside, tmp_path)
    assert (board.ticket(n).title, board.ticket(n).state) == ("Mine", State.DONE)
    assert not board.noted("failed")
