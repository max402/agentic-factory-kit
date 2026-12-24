import json
from dataclasses import replace
from pathlib import Path

import pytest

from afk.board.store import Board, BoardError, Decision
from afk.domain.history import Reviewed, Worked
from afk.domain.lifecycle import State
from afk.domain.review import Verdict
from afk.domain.tickets import Kind, Ticket
from afk.engine import answers, owner
from afk.engine.cost import RAN
from afk.engine.crew import Task
from afk.engine.report import MARK, collect, words
from tests.engine.test_loop import Outside, board, luck_of, run, ticket

__all__ = ["board"]


def name(number: int) -> str:
    return f"SHOP-{number}"


def waiting(board: Board, tmp_path: Path) -> tuple[Outside, int]:
    n = board.add(ticket(1), "me")
    outside = Outside(luck_of(1), risky={n})
    run(board, outside, tmp_path)
    return outside, n


def test_a_yes_merges_and_counts_once(board: Board, tmp_path: Path) -> None:
    outside, n = waiting(board, tmp_path)
    owner.approve(board, 1, "yes, 1 is fine")
    with pytest.raises(BoardError, match="does not wait"):
        owner.approve(board, 1)
    run(board, outside, tmp_path)
    assert board.ticket(n).state is State.DONE
    assert board.decisions()[0].words == "yes, 1 is fine"


def test_a_no_goes_back_to_the_developer_and_is_asked_again(board: Board, tmp_path: Path) -> None:
    outside, _ = waiting(board, tmp_path)
    owner.change(board, 1, "keep the table")
    run(board, outside, tmp_path)
    assert outside.merges == []
    assert [d.state for d in board.decisions()] == ["changed", "waiting"]
    settle = [e.detail["settle"] for e in board.events(1) if e.detail.get("settle")]
    assert "keep the table" in str(settle)


def test_a_yes_for_an_older_change_is_refused(board: Board, tmp_path: Path) -> None:
    outside, n = waiting(board, tmp_path)
    board.happened(n, "dev", Worked("another"))
    with pytest.raises(BoardError, match="another one"):
        owner.approve(board, 1)
    assert outside.merges == []


def test_another_choice_after_the_merge_makes_a_ticket(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1), "me")
    run(board, Outside(luck_of(1)), tmp_path)
    board.put_decision(Decision("How long are searches kept?", "90 days", "short list", n))
    owner.change(board, 1, "one year")
    follow = board.ticket(2)
    assert (follow.discovered_from, follow.state) == (n, State.SHAPING)
    assert "one year" in follow.title


def test_the_report_goes_on_where_it_ended(board: Board, tmp_path: Path) -> None:
    waiting(board, tmp_path)
    board.add(ticket(2), "me")
    run(board, Outside(luck_of(1), risky={1}), tmp_path)
    first = collect(board, board.mark(MARK))
    text = words(first, name)
    assert text.startswith("Waits for you, cannot be undone (1)\n  1  approved, but")
    assert "Finished (1)\n  SHOP-2  Change 2" in text
    board.set_mark(MARK, first.until)
    second = collect(board, board.mark(MARK))
    assert second.finished == []
    assert len(second.waiting) == 1  # until it is answered


def test_the_report_forgets_a_trouble_that_is_over(board: Board) -> None:
    n = board.add(ticket(1), "me")
    board.note(n, "afk", "failed", "review: no answer")
    assert [t[0] for t in collect(board, 0).trouble] == [n]
    board.move(n, State.SHAPING, "me")
    assert collect(board, 0).trouble == []
    board.note(n, "afk", "failed", "work it out: no answer")
    assert [t[2] for t in collect(board, 0).trouble] == ["work it out: no answer"]


def test_the_report_shows_what_matters_and_counts_the_rest(board: Board) -> None:
    n = board.add(ticket(1), "me")
    for i in range(1, 13):
        board.put_decision(Decision(f"Question {i}?", "yes", "so", n, matters=i > 3))
    got = collect(board, 0)
    assert [d.number for d in got.decided] == list(range(6, 13))
    assert "Smaller decisions: 5. `afk decisions --new` lists them." in words(got, name)
    later = collect(board, got.until)
    assert (later.decided, later.small) == ([], 0)
    assert "Smaller" not in words(later, name)


def test_a_wish_tells_one_decision_at_most(board: Board, tmp_path: Path) -> None:
    class Eager(Outside):
        def answer(self, task: Task) -> dict[str, object]:
            said = super().answer(task)
            if "decisions" in said:
                one = {"question": "Which?", "chosen": "red", "why": "plain", "matters": True}
                said["decisions"] = [one, one, {**one, "matters": "yes"}]
            return said

    board.move(board.add(Ticket(0, "A wish"), "me"), State.SHAPING, "me")
    run(board, Eager(luck_of(1)), tmp_path)
    assert [d.matters for d in board.decisions()] == [True, False, False]


def test_the_report_tells_how_far_a_milestone_is(board: Board) -> None:
    epic = board.add(replace(ticket(1), title="Offline", kind=Kind.EPIC), "me")
    done, _ = (board.add(ticket(n, part_of=epic), "me") for n in (2, 3))
    event = Reviewed(Verdict.CHANGES_REQUESTED, "abc")
    board.happened(done, "reviewer", event)
    text = words(collect(board, 0), name)
    assert "SHOP-1  Offline: 0 of 2 done, no date yet" in text
    assert "0 finished, 1 sent back" in text


def test_a_doubt_tells_the_owner_what_a_yes_would_lose(board: Board) -> None:
    told = {"lost": "All old orders.", "if_yes": "They go.", "if_no": "They stay.", "advice": "No."}
    said = answers.for_the_owner(json.dumps({"can_be_undone": "no", "waits": told, "try_it": " "}))
    assert said == {"waits": told}
    assert answers.for_the_owner(json.dumps({"can_be_undone": "yes", "waits": told})) == {}
    assert answers.for_the_owner("no JSON") == {}
    asked = Decision(
        "Merge?", "", "it cannot be undone", None, ("merge it", "send it back"), "", "waiting",
        effects=("They go.", "They stay."), lost="All old orders.", advice="No.",
    )  # fmt: skip
    board.put_decision(asked)
    text = words(collect(board, 0), str)
    for part in ("merge it (They go.)", "Gone for good: All old orders.", "advice: No."):
        assert part in text


def test_a_finished_ticket_says_how_to_try_it(board: Board) -> None:
    number = board.add(Ticket(0, "Sort", state=State.VERIFYING), "me")
    board.note(number, "a", RAN, "", {"try_it": "Press Sort."})
    board.move(number, State.DONE, "afk")
    assert "Sort. Try it: Press Sort." in words(collect(board, 0), str)


def test_a_talk_is_remembered(board: Board) -> None:
    board.put_talk(4, 12.5, " All is well. ")
    (talk,) = board.talks()
    assert (talk.minutes, talk.state) == (12.5, "All is well.")
