"""The news for the owner. Only facts from the board; the coordinator puts them into words."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from afk.board.store import DECISION, Board, Decision
from afk.domain.lifecycle import FINISHED, State

MARK = "reported"
UNPROVEN = "unproven"
SPLIT = "split"
OWNER = "owner"
MOST_DECISIONS = 7  # more is no conversation any more


@dataclass(frozen=True)
class Report:
    waiting: list[Decision]
    decided: list[Decision]  # those that matter
    small: int  # how many more there are
    finished: list[tuple[int, str]]
    parked: list[tuple[int, str, str]]
    trouble: list[tuple[int, str, str]]
    unproven: list[tuple[int, str, str]]
    found: list[tuple[int, str]]  # by afk, while it worked on something else
    split: list[tuple[int, str, list[int], str]]
    states: dict[str, int]
    until: int  # what the coordinator gives back when it has told all of it


def news_of_decisions(board: Board, after: int) -> list[Decision]:
    """Made or changed since then."""
    news, _ = board.news(after)
    new = {int(str(e.detail["number"])) for e in news if e.what == DECISION}
    return [d for d in board.decisions() if d.number in new]


def collect(board: Board, after: int) -> Report:
    news, until = board.news(after)
    tickets, decisions = board.tickets(), board.decisions()
    moved: dict[int, tuple[str, str]] = {}
    failed: dict[int, str] = {}
    for e in news:
        state = e.detail.get("state")
        if e.what == "moved" and isinstance(state, list):
            moved[e.ticket] = (str(state[-1]), e.why)
        if e.what in {"moved", SPLIT}:
            failed.pop(e.ticket, None)  # it went on, so the trouble is over
        if e.what in {"failed", "away"}:
            failed[e.ticket] = e.why
    made = [d for d in news_of_decisions(board, after) if d.state == "accepted"]
    told = [d for d in made if d.matters][-MOST_DECISIONS:]
    return Report(
        [d for d in decisions if d.state == "waiting"],
        told,
        len(made) - len(told),
        [(n, tickets[n].title) for n, (state, _) in moved.items() if state == State.DONE],
        [
            (n, tickets[n].title, why)
            for n, (state, why) in moved.items()
            if state in {State.PARKED, State.CANCELLED}
        ],
        [
            (n, tickets[n].title, why)
            for n, why in failed.items()
            if tickets[n].state not in FINISHED | {State.PARKED}
        ],
        [(e.ticket, tickets[e.ticket].title, e.why) for e in news if e.what == UNPROVEN],
        [
            (e.ticket, tickets[e.ticket].title)
            for e in news
            if e.what == "created" and e.who != OWNER and tickets[e.ticket].discovered_from
        ],
        [
            (e.ticket, tickets[e.ticket].title, _numbers(e.detail["parts"]), e.why)
            for e in news
            if e.what == SPLIT
        ],
        dict(Counter(t.state.value for t in tickets.values())),
        until,
    )


def _numbers(value: object) -> list[int]:
    return [int(v) for v in value] if isinstance(value, list) else []


def words(r: Report, name: Callable[[int], str]) -> str:
    parts: list[tuple[str, list[str]]] = [
        ("Waits for you, cannot be undone", [decision_line(d, name) for d in r.waiting]),
        (
            "Decided by afk, say so if you want something else",
            [decision_line(d, name) for d in r.decided],
        ),
        ("Finished", [f"{name(n)}  {title}" for n, title in r.finished]),
        (
            "Not proven after the merge",
            [f"{name(n)}  {t}: {why[:300]}" for n, t, why in r.unproven],
        ),
        (
            "Split, because one ticket was too big",
            [
                f"{name(n)}  {title}: {', '.join(map(name, parts))}. {why}"
                for n, title, parts, why in r.split
            ],
        ),
        ("Found by afk", [f"{name(n)}  {title}" for n, title in r.found]),
        ("Put aside", [f"{name(n)}  {title}: {why}" for n, title, why in r.parked]),
        ("Attention", [f"{name(n)}  {title}: {why[:200]}" for n, title, why in r.trouble]),
    ]
    told = [
        f"{head} ({len(lines)})\n" + "\n".join(f"  {x}" for x in lines)
        for head, lines in parts
        if lines
    ]
    if r.small:
        told.append(f"Smaller decisions: {r.small}. `afk decisions --new` lists them.")
    now = ", ".join(f"{n} {state}" for state, n in r.states.items()) or "no tickets"
    return "\n\n".join([*(told or ["Nothing new."]), f"The board now: {now}"])


def decision_line(d: Decision, name: Callable[[int], str]) -> str:
    parts = [f"{d.question.rstrip('.')}{f' ({name(d.ticket)})' if d.ticket else ''}"]
    if d.chosen:
        parts.append(f"Chosen: {d.chosen}")
    if d.why and d.state != "waiting":
        parts.append(f"Why: {d.why}")
    if d.options:
        parts.append(f"Options: {'; '.join(d.options)}")
    if d.undo:
        parts.append(f"To undo it: {d.undo}")
    return f"{d.number}  " + " | ".join(parts)
