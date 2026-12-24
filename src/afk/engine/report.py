"""The news for the owner. Only facts from the board; the coordinator puts them into words."""

import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from itertools import zip_longest

from afk.board.history import event_from_data
from afk.board.store import DECISION, HISTORY, Board, Decision, Entry
from afk.domain.history import ArchitectReviewed, Reviewed
from afk.domain.lifecycle import FINISHED, State
from afk.domain.milestones import Progress, milestones
from afk.domain.review import Verdict
from afk.engine.cost import RAN, WASTED, Sum, short
from afk.engine.health import SIGN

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
    try_it: dict[int, str]  # how a user sees what a finished ticket has brought
    parked: list[tuple[int, str, str]]
    trouble: list[tuple[int, str, str]]
    unproven: list[tuple[int, str, str]]
    found: list[tuple[int, str]]  # by afk, while it worked on something else
    split: list[tuple[int, str, list[int], str]]
    milestones: list[Progress]
    sent_back: int  # reviews that asked for a repair
    read: int  # tokens, cached ones included
    has_brief: bool
    signs: list[Entry]  # judged by the health check, without those to ignore
    states: dict[str, int]
    until: int  # what the coordinator gives back when it has told all of it


def news_of_decisions(board: Board, after: int) -> list[Decision]:
    """Made or changed since then."""
    news, _ = board.news(after)
    new = {int(str(e.detail["number"])) for e in news if e.what == DECISION}
    return [d for d in board.decisions() if d.number in new]


def collect(board: Board, after: int, now: float | None = None) -> Report:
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
    used = Sum()
    for e in news:
        if e.what in {RAN, WASTED}:
            used.add(e.detail)
    ended = [n for n, (state, _) in moved.items() if state == State.DONE]
    made = [d for d in news_of_decisions(board, after) if d.state == "accepted"]
    told = [d for d in made if d.matters][-MOST_DECISIONS:]
    return Report(
        [d for d in decisions if d.state == "waiting"],
        told,
        len(made) - len(told),
        [(n, tickets[n].title) for n in ended],
        {
            e.ticket: str(e.detail["try_it"])
            for e in board.noted(RAN)
            if e.ticket in ended and e.detail.get("try_it")
        },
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
        milestones(tickets, _finished_at(board), time.time() if now is None else now),
        sum(_sent_back(e) for e in news),
        used.read,
        bool(board.brief()),
        [e for e in news if e.what == SIGN and e.detail["verdict"] == "ticket"],
        dict(Counter(t.state.value for t in tickets.values())),
        until,
    )


def _sent_back(entry: Entry) -> bool:
    if entry.what != HISTORY:
        return False
    event = event_from_data(entry.detail["event"])  # type: ignore[arg-type]
    if isinstance(event, ArchitectReviewed):
        return not event.approved
    back = {Verdict.CHANGES_REQUESTED, Verdict.SENIOR, Verdict.OWNER}
    return isinstance(event, Reviewed) and event.verdict in back


def _finished_at(board: Board) -> dict[int, float]:
    return {
        e.ticket: datetime.fromisoformat(e.at).timestamp()
        for e in board.noted("moved")
        if isinstance(state := e.detail.get("state"), list) and state[-1] == State.DONE
    }


def _numbers(value: object) -> list[int]:
    return [int(v) for v in value] if isinstance(value, list) else []


def words(r: Report, name: Callable[[int], str]) -> str:
    parts: list[tuple[str, list[str]]] = [
        ("Waits for you, cannot be undone", [decision_line(d, name) for d in r.waiting]),
        (
            "Decided by afk, say so if you want something else",
            [decision_line(d, name) for d in r.decided],
        ),
        (
            "Finished",
            [
                f"{name(n)}  {title}" + (f". Try it: {r.try_it[n]}" if n in r.try_it else "")
                for n, title in r.finished
            ],
        ),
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
        ("Trouble that came up again and again", [_sign_line(e) for e in r.signs]),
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
    if r.finished or r.sent_back:
        used = f", {short(r.read)} tokens read" if r.read else ""
        told.append(
            f"In short: {len(r.finished)} finished, {r.sent_back} sent back by a review{used}"
        )
    now = ", ".join(f"{n} {state}" for state, n in r.states.items()) or "no tickets"
    told = told or ["Nothing new."]
    if goals := [f"  {_milestone_line(m, name)}" for m in r.milestones if m.total]:
        told.append("\n".join(["Milestones", *goals]))
    told.append(f"The board now: {now}")
    if not r.has_brief:
        told.append("There is no product brief yet: `afk session --first` leads to one.")
    return "\n\n".join(told)


def _sign_line(e: Entry) -> str:
    where = e.detail.get("where") or "afk has no board of its own to put it on"
    return f"{e.detail['sign']}: {e.why} ({e.detail['title']}, {where})"


def _milestone_line(m: Progress, name: Callable[[int], str]) -> str:
    when = "no date yet"
    if m.expected is not None:
        when = f"done about {datetime.fromtimestamp(m.expected).astimezone():%d %B %Y}"
    elif m.done == m.total:
        when = "nothing is left in it"
    return f"{name(m.number)}  {m.title}: {m.done} of {m.total} done, {when}"


def decision_line(d: Decision, name: Callable[[int], str]) -> str:
    parts = [f"{d.question.rstrip('.')}{f' ({name(d.ticket)})' if d.ticket else ''}"]
    if d.chosen:
        parts.append(f"Chosen: {d.chosen}")
    if d.why and d.state != "waiting":
        parts.append(f"Why: {d.why}")
    if d.options:
        options = [
            f"{o} ({e})" if e else o for o, e in zip_longest(d.options, d.effects, fillvalue="")
        ]
        parts.append(f"Options: {'; '.join(options)}")
    if d.lost:
        parts.append(f"Gone for good: {d.lost}")
    if d.advice:
        parts.append(f"The agent's advice: {d.advice}")
    if d.undo:
        parts.append(f"To undo it: {d.undo}")
    return f"{d.number}  " + " | ".join(parts)
