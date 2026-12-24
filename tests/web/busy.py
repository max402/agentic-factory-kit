"""A made-up project with something for every screen."""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from afk.board.store import Board, Decision, Link, OpenStep
from afk.domain.history import ArchitectReviewed, Reviewed, Worked
from afk.domain.lifecycle import State
from afk.domain.review import Verdict
from afk.domain.tickets import Criterion, Kind, Lane, Method, Priority, Proof, Size, Ticket
from afk.engine import owner
from afk.engine.report import MARK

CONFIG = """
[project]
key = "SHOP"

[agents]
ada = { provider = "north", model = "big", level = 3 }
bob = { provider = "south", model = "mid", level = 2 }
cleo = { provider = "home", model = "small", level = 1 }

[roles]
analyst = ["ada"]
dev = ["bob", "cleo"]
senior_dev = ["ada"]
reviewer = ["ada"]
"""
MACHINE = """
[providers.home]
tool = "north"
url = "http://127.0.0.1:1"
slots = 1
"""
PATH = {
    State.SHAPING: [State.SHAPING],
    State.READY: [State.SHAPING, State.READY],
    State.BUILDING: [State.SHAPING, State.READY, State.BUILDING],
    State.CHECKING: [State.SHAPING, State.READY, State.BUILDING, State.CHECKING],
}
PATH[State.REVIEWING] = [*PATH[State.CHECKING], State.REVIEWING]
PATH[State.REPAIRING] = [*PATH[State.REVIEWING], State.REPAIRING]
PATH[State.DONE] = [*PATH[State.REVIEWING], State.MERGING, State.VERIFYING, State.DONE]
WORK = [
    ("Show the price in the list", State.DONE, 6),
    ("Keep the basket after a restart", State.DONE, 4),
    ("Sort by price", State.DONE, 3),
    ("Search while typing", State.DONE, 0.3),
    ("Pay by card <script>alert(1)</script>", State.REPAIRING, 1),
    ("Send the bill by mail", State.REVIEWING, 0.5),
    ("Choose a delivery day", State.BUILDING, 0.1),
    ("Remember the address", State.READY, 2),
    ("Give vouchers", State.SHAPING, 2),
    ("Drop the old price table", State.CHECKING, 1),
]


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC)
        self.shift = timedelta()

    def ago(self, days: float) -> None:
        self.shift = timedelta(days=days)

    def __call__(self) -> datetime:
        return self.now - self.shift


def fill(path: Path, state: Path) -> None:
    """`state`: afk's state folder, for what the agents and the loop leave there."""
    clock = Clock()
    with Board.open(path, now=clock) as board:
        clock.ago(8)
        epic = board.add(Ticket(0, "Shop opens", Kind.EPIC, State.SHAPING), "owner")
        for title, where, days in WORK:
            clock.ago(8)
            n = board.add(
                Ticket(
                    0, title, story=f"As a buyer I want this: {title}.", part_of=epic,
                    criteria=(
                        Criterion("AC1", "It works", Proof(Method.CI, "test_it")),
                        Criterion("AC2", "It is quick", Proof(Method.DIFF)),
                    ),
                    out_of_scope=("Refunds",),
                    files=(f"shop/{n_of(title)}.py",),
                    lane=Lane.CAREFUL if "Pay" in title else Lane.STANDARD,
                    size=Size.S, level=1, priority=Priority.P1,
                ),
                "ada",
            )  # fmt: skip
            clock.ago(days)
            _bring(board, n, where)
        for n in (9, 10):
            board.link(n, Link.BLOCKED_BY, 6, "ada")
        clock.ago(1)
        _decide(board, clock)
        clock.ago(0.02)
        board.note(6, "afk", "failed", "review: SHOP-6 lost the connection", {"action": "review"})
        board.note(5, "afk", "unproven", "AC2 failed after the merge: 3 s instead of 1 s")
        _run(board, state, 8, "bob", "build", 11 * 60)
        _run(board, state, 7, "ada", "review", 4 * 60)
    _around(state)


def n_of(title: str) -> int:
    return next(i for i, w in enumerate(WORK, 2) if w[0] == title)


def _bring(board: Board, n: int, where: State) -> None:
    for to in PATH.get(where, []):
        board.move(n, to, "afk")
        if to is State.BUILDING:
            _ran(board, n, "bob", "dev", 1_200_000)
            board.happened(n, "bob", Worked(f"c{n}"), "It is built.")
        if to is State.REVIEWING:
            sent = where is State.REPAIRING or n == 3
            verdict = Verdict.CHANGES_REQUESTED if sent else Verdict.APPROVED
            _ran(board, n, "ada", "reviewer", 300_000)
            said = ["AC1: pass, test_it is green", "AC2: fail, no limit"]
            board.happened(n, "ada", Reviewed(verdict, f"c{n}"), answers=said)
            board.happened(n, "ada", ArchitectReviewed(True, f"c{n}"))


def _ran(board: Board, n: int, who: str, role: str, tokens: int) -> None:
    agent = {"name": who, "provider": "north"}
    detail = {"role": role, "agent": agent, "tokens": [tokens, 9000], "seconds": 700}
    if role == "dev":
        detail["try_it"] = "Open the list"
    board.note(n, who, "ran", "", detail)
    if n == 6 and role == "dev":
        board.note(n, "cleo", "wasted", "it gave no answer", detail)


def _decide(board: Board, clock: Clock) -> None:
    old = Decision("How is a voucher checked?", "On the server", "It is safer", 2,
                   ("On the server", "In the app"), "a new ticket", matters=True)  # fmt: skip
    board.put_decision(old, "ada")
    _, until = board.news(0)
    board.set_mark(MARK, until)
    board.put_talk(until, 14, "The shop is on track.")
    clock.ago(0.4)
    board.put_decision(
        Decision("Which days can be chosen?", "Monday to Saturday", "The shop is closed on "
                 "Sunday", 8, ("Monday to Saturday", "Every day"), "one line", matters=True),
        "ada",
    )  # fmt: skip
    board.put_decision(Decision("A small one", "yes", "", 8), "ada")
    owner.change(board, 1, "In the app", "I want it to work without a network")
    board.put_decision(
        Decision(
            "Approved, but the merge cannot be undone: it deletes a table", "",
            "only the owner can decide this", 11, ("merge it", "send it back"), "", "waiting",
            effects=("The old prices go", "The table stays"), lost="All prices before 2025",
            advice="No, unless there is a copy",
        )
    )  # fmt: skip
    board.move(9, State.PARKED, "afk", "nobody can build it yet")


def _run(board: Board, state: Path, n: int, who: str, action: str, age: float) -> None:
    logs = state / "runs" / f"{n}-{action}"
    logs.mkdir(parents=True)
    agent = {"name": who, "provider": "north"}
    (logs / "agent.json").write_text(json.dumps({"agent": agent, "begun": time.time() - age}))
    board.put_step(OpenStep(n, action, str(logs)))


def _around(state: Path) -> None:
    now = time.time()
    (state / "usage").mkdir(parents=True)
    week = {"name": "week", "used": 62.0, "resets_at": now + 2 * 86400, "length": 7 * 86400}
    north = {"windows": [week], "unknown": "", "at": now - 60}
    (state / "usage" / "north.json").write_text(json.dumps(north))
    south = {"windows": [week | {"used": 100.0}], "unknown": "", "at": now - 60}
    (state / "usage" / "south.json").write_text(json.dumps(south))
