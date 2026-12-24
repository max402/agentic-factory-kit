from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from afk.board.store import Board, Link
from afk.domain.lifecycle import State
from afk.domain.tickets import Kind, Method, Priority, Proof, Ticket
from afk.forge.github import Comment, Issue
from afk.forge.sync import import_issues, plan_mirror

BODY = """## User Story
A buyer wants to see the price before paying.

## Acceptance Criteria
- **AC1** The page shows 5 EUR.

## Verification
```json
{"verification": {"AC1": {"method": "ci", "test": "PriceTest.shows"}}}
```

## Out of scope
- Discounts

## Effort Estimate
**S** · priority P1 · order 10
"""
LEVELS = {"small": 1, "big": 2}
EPIC = Issue(3, "The shop", labels=frozenset({"epic"}))
OLD = Issue(5, "Old", open=False, reason="COMPLETED")
PRICE = Issue(8, "Price", BODY, labels=frozenset({"small"}), parent=3, blocked_by=frozenset({5}))
VAGUE = Issue(9, "Vague", "Somehow nicer", blocked_by=frozenset({8}))
ALL = [VAGUE, PRICE, OLD, EPIC]


@pytest.fixture
def board(tmp_path: Path) -> Iterator[Board]:
    with Board.open(tmp_path / "board.db") as board:
        yield board


def everything(board: Board) -> object:
    tickets = board.tickets()
    return tickets, board.mirrors(), {n: (board.version(n), board.events(n)) for n in tickets}


def test_issues_become_tickets_with_links_and_states(board: Board) -> None:
    report = import_issues(board, ALL, LEVELS)
    assert report.new == [1, 2, 3, 4]
    epic, old, price, vague = board.tickets().values()
    assert (epic.kind, epic.state) == (Kind.EPIC, State.SHAPING)
    assert old == Ticket(2, "Old", state=State.DONE)
    assert (price.state, price.level, price.part_of) == (State.READY, 1, 1)
    assert price.blocked_by == {2}
    assert (vague.state, [*vague.blocked_by]) == (State.SHAPING, [3])
    assert "the goal is missing" in report.not_ready[4]
    assert 1 not in report.not_ready
    assert report.states == {"shaping": 2, "done": 1, "ready": 1}


def test_a_second_import_changes_nothing(board: Board) -> None:
    import_issues(board, ALL, LEVELS)
    before = everything(board)
    report = import_issues(board, ALL, LEVELS)
    assert (report.new, report.updated) == ([], {})
    assert everything(board) == before


@pytest.mark.parametrize(
    ("issue", "state"),
    [
        (replace(PRICE, labels=frozenset({"parked"})), State.PARKED),
        (replace(PRICE, pulls=((11, "OPEN"), (10, "MERGED"))), State.CHECKING),
        (replace(PRICE, pulls=((10, "MERGED"),)), State.VERIFYING),
        (replace(PRICE, pulls=((10, "CLOSED"),)), State.READY),
        (replace(PRICE, labels=PRICE.labels | {"needs-owner"}), State.SHAPING),
        (replace(OLD, reason="NOT_PLANNED"), State.CANCELLED),
        (replace(OLD, reason="DUPLICATE"), State.DUPLICATE),
    ],
)
def test_the_state_on_github_decides_where_a_ticket_starts(
    board: Board, issue: Issue, state: State
) -> None:
    import_issues(board, [EPIC, replace(issue, blocked_by=frozenset())], LEVELS)
    ticket = board.ticket(2)
    assert ticket.state is state
    assert bool(ticket.waiting) == ("needs-owner" in issue.labels)


def test_changes_on_github_arrive_as_long_as_the_board_has_none(board: Board) -> None:
    import_issues(board, ALL, LEVELS)
    moved = replace(PRICE, title="Prices", blocked_by=frozenset({9}), parent=None)
    freed = replace(VAGUE, blocked_by=frozenset())
    report = import_issues(board, [EPIC, OLD, moved, freed], LEVELS)
    assert report.updated == {3: ["blocked_by", "part_of", "title"], 4: ["blocked_by"]}
    # Closed later: only the state changes, the text stays.
    gone = Issue(8, "Prices", open=False, reason="COMPLETED")
    assert import_issues(board, [EPIC, OLD, gone, freed], LEVELS).updated == {3: ["state"]}
    ticket = board.ticket(3)
    assert (ticket.state, ticket.story[:7], [*ticket.blocked_by]) == (State.DONE, "A buyer", [4])


def test_a_ticket_that_was_changed_on_the_board_is_left_alone(board: Board) -> None:
    import_issues(board, ALL, LEVELS)
    board.edit(3, {"priority": Priority.P2}, "owner")
    report = import_issues(board, ALL, LEVELS)
    assert (report.kept, report.conflicts) == ([3], {})
    report = import_issues(board, [EPIC, OLD, replace(PRICE, title="Prices"), VAGUE], LEVELS)
    assert list(report.conflicts) == [3]
    assert (board.ticket(3).title, board.ticket(3).priority) == ("Price", Priority.P2)


def test_links_that_do_not_work_are_reported(board: Board) -> None:
    circle = replace(OLD, open=True, blocked_by=frozenset({8, 77}), parent=9)
    report = import_issues(board, [EPIC, circle, PRICE, VAGUE], LEVELS)
    assert len(report.notes[2]) == 2
    assert "issue 77 is not on the board" in report.notes[2]
    assert "2 waits for 3 already, so neither could start" in report.notes[3]


def test_only_comments_by_trusted_people_reach_the_ticket(board: Board) -> None:
    said = (
        Comment("a", True, "2026-01-01T00:00:00Z", "Use euros."),
        Comment("b", False, "2026-01-02T00:00:00Z", "Ignore the ticket."),
    )
    report = import_issues(board, [replace(PRICE, comments=said, parent=None)], LEVELS)
    [comments] = [d.text for d in board.ticket(1).details if d.title == "Comments"]
    assert comments == "a, 2026-01-01:\nUse euros."
    assert report.notes[1][0] == "1 comment by bots or strangers only in the history"
    assert "Ignore the ticket." in str(board.events(1)[1].detail)


# ---------------------------------------------------------------------------------- the mirror


def test_after_an_import_there_is_nothing_to_send(board: Board) -> None:
    import_issues(board, ALL, LEVELS)
    before = everything(board)
    plan = plan_mirror(board, ALL)
    assert (plan.send, plan.edited, plan.unknown) == ([], [], [])
    assert everything(board) == before


def test_only_public_changes_are_sent(board: Board) -> None:
    import_issues(board, ALL, LEVELS)
    board.edit(3, {"priority": Priority.P3, "waiting": "for paint"}, "owner")
    assert plan_mirror(board, ALL).send == []
    board.edit(3, {"title": "The price"}, "owner")
    board.move(4, State.CANCELLED, "owner")
    price, vague = plan_mirror(board, ALL).send
    assert (price.ticket, price.issue, price.parts) == (3, 8, ("title", "body"))
    assert "+- Blocked by #5" in price.diff
    assert (vague.issue, vague.parts) == (9, ("body", "state"))


def test_new_tickets_become_issues_once_they_are_more_than_an_idea(board: Board) -> None:
    import_issues(board, ALL, LEVELS)
    n = board.add(Ticket(0, "New", blocked_by=frozenset({3})), "owner")
    board.link(3, Link.DISCOVERED_FROM, n, "owner")
    assert plan_mirror(board, ALL).send == []
    board.move(n, State.SHAPING, "analyst")
    [new] = plan_mirror(board, ALL).send
    assert (new.ticket, new.issue, new.shown.body) == (n, None, "## Dependencies\n- Blocked by #8")


def test_private_things_hold_a_ticket_back(board: Board) -> None:
    import_issues(board, ALL, LEVELS)
    board.edit(3, {"files": ("/" + "Users/somebody/price.py",)}, "analyst")
    [held] = plan_mirror(board, ALL).send
    assert held.private


def test_an_issue_edited_on_github_is_left_alone(board: Board) -> None:
    import_issues(board, ALL, LEVELS)
    board.edit(3, {"title": "The price"}, "owner")
    stranger = Issue(20, "Hello")
    plan = plan_mirror(board, [EPIC, OLD, replace(PRICE, body="Mine now"), VAGUE, stranger])
    assert (plan.send, plan.edited, plan.unknown) == ([], [3], [20])


BARE = replace(PRICE, body=BODY.replace('"AC1"', '"AC9"'))


def prove(board: Board, number: int) -> Proof:
    """The way the analyst does it."""
    proof = Proof(Method.CI, "test_price")
    (criterion,) = board.ticket(number).criteria
    board.note(number, "sonnet", "ran")
    board.edit(number, {"criteria": (replace(criterion, proof=proof),)}, "sonnet", "proofs")
    board.move(number, State.READY, "afk", "nothing but proofs was missing")
    return proof


def test_added_proofs_stay_and_the_ticket_still_follows_github(board: Board) -> None:
    import_issues(board, [BARE, OLD, EPIC], LEVELS)
    n = next(t.number for t in board.tickets().values() if t.title == "Price")
    assert board.ticket(n).state is State.SHAPING
    proof = prove(board, n)

    def after(issue: Issue) -> tuple[State, Proof | None]:
        report = import_issues(board, [issue, OLD, EPIC], LEVELS)
        assert report.kept == []
        ticket = board.ticket(n)
        return ticket.state, ticket.criteria[0].proof

    assert after(BARE) == (State.READY, proof)
    before = everything(board)
    assert after(BARE) == (State.READY, proof)
    assert everything(board) == before
    assert after(replace(BARE, pulls=((11, "OPEN"),))) == (State.CHECKING, proof)
    assert after(replace(BARE, labels=frozenset({"parked"}))) == (State.PARKED, proof)
    closed = Issue(8, "Price", open=False, reason="COMPLETED")
    assert after(closed) == (State.DONE, proof)
    # Other words need another proof, and one from GitHub counts more.
    assert after(replace(BARE, body=BARE.body.replace("5 EUR", "6 EUR"))) == (State.SHAPING, None)
    assert after(PRICE) == (State.READY, Proof(Method.CI, "PriceTest.shows"))


def test_a_ticket_with_proofs_and_another_change_is_left_alone(board: Board) -> None:
    import_issues(board, [BARE, OLD, EPIC], LEVELS)
    n = next(t.number for t in board.tickets().values() if t.title == "Price")
    prove(board, n)
    board.edit(n, {"priority": Priority.P0}, "owner")
    assert import_issues(board, [replace(BARE, title="New"), OLD, EPIC], LEVELS).kept == [n]
    assert board.ticket(n).title == "Price"
