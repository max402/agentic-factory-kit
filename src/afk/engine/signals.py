"""Signs that something is wrong, found by fixed rules in what the board has written down.

No model is asked here. Each sign has a fingerprint, so the same fault counts up instead of being
reported again and again.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from statistics import median

from afk.board.store import Board, Entry
from afk.domain.lifecycle import FINISHED, State
from afk.domain.tickets import Kind, Ticket
from afk.engine.cost import RAN, WASTED

SAME_FAULT = 3  # times
MANY_REPAIRS = 3
DEAR, SLOW = 4, 4  # times the usual
ENOUGH = 5  # to say what is usual
AT_LEAST = 1800.0  # seconds; a short run is never slow
NO_USE = 0.3  # share of an agent's runs without a result
STANDS = 86400.0  # seconds without anything new
RESTS = {State.IDEA, State.SHAPING, State.READY, State.PARKED} | FINISHED


@dataclass(frozen=True)
class Signal:
    fingerprint: str
    text: str
    count: int
    tickets: tuple[int, ...]
    evidence: tuple[str, ...] = field(default=())


def signals(board: Board, after: int, now: float) -> list[Signal]:
    """From what happened after the event with this number; what is usual, from everything."""
    everything, _ = board.news(0)
    news, _ = board.news(after)
    tickets = board.tickets()
    return [
        *_same_faults(news),
        *_repairs(news),
        *_dear(everything, news, tickets),
        *_slow(everything, news),
        *_no_use(news),
        *_stands(everything, tickets, now),
    ]


def _plain(text: str) -> str:
    """Without what differs from case to case: numbers, commits, paths, quoted words."""
    text = re.sub(r"`[^`]*`|'[^']*'|\"[^\"]*\"", "…", text)
    text = re.sub(r"\S*/\S+|\b[0-9a-f]{7,40}\b", "…", text)
    return re.sub(r"\d+", "#", text).strip()[:120]


def _same_faults(news: Sequence[Entry]) -> list[Signal]:
    found: dict[str, list[Entry]] = defaultdict(list)
    for e in news:
        if e.what in {"failed", "away"}:
            found[f"{e.what}: {_plain(e.why)}"].append(e)
    return [
        Signal(
            what, f"{_times(es)}: {es[-1].why[:200]}", len(es), _tickets(es),
            tuple(map(_words, es[-3:])),
        )
        for what, es in found.items()
        if len(es) >= SAME_FAULT or any("trace" in e.detail for e in es)  # afk itself broke
    ]  # fmt: skip


def _repairs(news: Sequence[Entry]) -> list[Signal]:
    times = Counter(
        e.ticket for e in news if _state(e) == State.REPAIRING
    )  # fmt: skip
    return [
        Signal(
            f"repairs:{n}", f"The ticket went back to be repaired {count} times", count, (n,),
            tuple(e.why[:300] for e in news if e.ticket == n and _state(e) == State.REPAIRING)[-3:],
        )
        for n, count in times.items()
        if count >= MANY_REPAIRS
    ]  # fmt: skip


def _dear(
    everything: Sequence[Entry], news: Sequence[Entry], tickets: Mapping[int, Ticket]
) -> list[Signal]:
    read: Counter[int] = Counter()
    for e in everything:
        if e.what in {RAN, WASTED}:
            read[e.ticket] += _tokens(e)
    done = [read[n] for n, t in tickets.items() if t.state is State.DONE and read[n]]
    if len(done) < ENOUGH:
        return []
    usual, lately = median(done), {e.ticket for e in news if e.what in {RAN, WASTED}}
    return [
        Signal(
            f"dear:{n}", f"The ticket has read {tokens:,} tokens; {usual:,.0f} are usual",
            round(tokens / usual), (n,),
        )
        for n, tokens in read.items()
        if n in lately and tokens > DEAR * usual
    ]  # fmt: skip


def _slow(everything: Sequence[Entry], news: Sequence[Entry]) -> list[Signal]:
    took: dict[tuple[str, str], list[float]] = defaultdict(list)
    for e in everything:
        if e.what == RAN and (seconds := _seconds(e)):
            took[str(e.detail["role"]), e.who].append(seconds)
    late: dict[tuple[str, str], list[Entry]] = defaultdict(list)
    for e in news:
        key = str(e.detail.get("role")), e.who
        usual = median(took[key]) if e.what == RAN and len(took[key]) >= ENOUGH else None
        if usual is not None and _seconds(e) > max(AT_LEAST, SLOW * usual):
            late[key].append(e)
    return [
        Signal(
            f"slow:{role}:{who}",
            f"{who} as {role} took {max(map(_seconds, es)) / 60:.0f} minutes;"
            f" {median(took[role, who]) / 60:.0f} are usual",
            len(es), _tickets(es),
        )
        for (role, who), es in late.items()
    ]  # fmt: skip


def _no_use(news: Sequence[Entry]) -> list[Signal]:
    runs = Counter((e.who, str(e.detail["role"])) for e in news if e.what in {RAN, WASTED})
    lost: dict[tuple[str, str], list[Entry]] = defaultdict(list)
    for e in news:
        if e.what == WASTED:
            lost[e.who, str(e.detail["role"])].append(e)
    return [
        Signal(
            f"no use:{role}:{who}",
            f"{len(es)} of {runs[who, role]} runs of {who} as {role} came to nothing",
            len(es), _tickets(es), tuple(e.why for e in es[-3:]),
        )
        for (who, role), es in lost.items()
        if len(es) >= SAME_FAULT and len(es) >= NO_USE * runs[who, role]
    ]  # fmt: skip


def _stands(everything: Sequence[Entry], tickets: Mapping[int, Ticket], now: float) -> list[Signal]:
    last = {e.ticket: datetime.fromisoformat(e.at).timestamp() for e in everything}
    return [
        Signal(
            f"stands:{n}", f"Nothing has happened for {(now - last[n]) / 3600:.0f} hours",
            1, (n,), (f"{t.state}, {t.waiting}".rstrip(", "),),
        )
        for n, t in tickets.items()
        if t.state not in RESTS and t.kind is not Kind.EPIC and n in last and now - last[n] > STANDS
    ]  # fmt: skip


def _state(entry: Entry) -> object:
    state = entry.detail.get("state")
    return state[-1] if isinstance(state, list) else None


def _times(entries: Sequence[Entry]) -> str:
    n = len(entries)
    return "afk broke down once" if n == 1 else f"The same trouble, {n} times"


def _words(entry: Entry) -> str:
    trace = str(entry.detail.get("trace", ""))[-800:]
    return f"{entry.at} {entry.why[:300]} {trace}".rstrip()


def _tickets(entries: Sequence[Entry]) -> tuple[int, ...]:
    return tuple(dict.fromkeys(e.ticket for e in entries))


def _tokens(entry: Entry) -> int:
    tokens = entry.detail.get("tokens")
    return int(tokens[0]) if isinstance(tokens, list) else 0


def _seconds(entry: Entry) -> float:
    seconds = entry.detail.get("seconds")
    return float(seconds) if isinstance(seconds, int | float) else 0.0
