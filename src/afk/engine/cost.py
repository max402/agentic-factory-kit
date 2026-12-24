"""What the work has cost in tokens, from the runs on the board."""

from collections.abc import Callable
from dataclasses import dataclass, field

from afk.board.store import Board, Entry
from afk.domain.lifecycle import Role, State
from afk.engine.crew import Done

RAN = "ran"
WASTED = "wasted"  # a run whose result could not be used

KINDS = {
    Role.ANALYST: "planning",
    Role.DEV: "building",
    Role.SENIOR_DEV: "building",
    Role.REVIEWER: "reviewing",
    Role.ARCHITECT: "judging the design",
    Role.QA: "trying it",
}


@dataclass
class Sum:
    runs: int = 0
    read: int = 0  # cached tokens included
    cached: int = 0
    unknown: int = 0  # runs that do not say how much was cached
    written: int = 0
    seconds: float = 0

    def add(self, detail: dict[str, object]) -> None:
        tokens = detail.get("tokens")
        read, written = tokens if isinstance(tokens, list) else (0, 0)
        cached, seconds = detail.get("cached"), detail.get("seconds")
        self.runs += 1
        self.read += read
        self.written += written
        self.cached += cached if isinstance(cached, int) else 0
        self.unknown += not isinstance(cached, int)
        self.seconds += seconds if isinstance(seconds, int | float) else 0


@dataclass
class Cost:
    finished: int
    all: Sum = field(default_factory=Sum)
    kinds: dict[str, Sum] = field(default_factory=dict)
    agents: dict[str, Sum] = field(default_factory=dict)
    tickets: dict[int, Sum] = field(default_factory=dict)


def used(role: Role, done: Done) -> dict[str, object]:
    reply = done.reply
    return {
        "role": role.value,
        "agent": vars(done.agent),
        "tokens": [reply.input_tokens, reply.output_tokens],
        "cached": reply.cached_tokens,
        "seconds": round(done.seconds),
        "prompt": done.prompt,
        "logs": str(done.logs),
    }


def cost_of(board: Board, since: str = "") -> Cost:
    """`since`: a time as the board writes it. What was spent on tickets still open counts too."""
    built: set[int] = set()
    ended = {
        e.ticket
        for e in board.noted("moved")
        if e.at >= since and _state(e) == State.DONE
    }  # fmt: skip
    out = Cost(len(ended))
    for e in board.noted(RAN, WASTED):
        role = Role(str(e.detail["role"]))
        kind = KINDS[role]
        if kind == "building":
            kind = "repairing" if e.ticket in built else kind
            if e.what == RAN:
                built.add(e.ticket)
        if e.what == WASTED:
            kind = "without a result"
        if e.at < since:
            continue
        sums = (
            out.all, out.kinds.setdefault(kind, Sum()), out.agents.setdefault(e.who, Sum()),
            out.tickets.setdefault(e.ticket, Sum()),
        )  # fmt: skip
        for total in sums:
            total.add(e.detail)
    return out


def _state(entry: Entry) -> object:
    state = entry.detail.get("state")
    return state[-1] if isinstance(state, list) else None


def cost_words(cost: Cost, name: Callable[[int], str]) -> str:
    if not cost.all.runs:
        return "no runs yet"
    each = f", {short(cost.all.read // cost.finished)} read for each" if cost.finished else ""
    lines = [f"{cost.finished} tickets finished{each}", "", _row("", None)]
    dear = sorted(cost.tickets.items(), key=lambda x: -x[1].read)[:5]
    for rows in (
        [("all", cost.all)],
        sorted(cost.kinds.items(), key=lambda x: -x[1].read),
        sorted(cost.agents.items(), key=lambda x: -x[1].read),
        [(name(n), s) for n, s in dear],
    ):
        lines += [*(_row(what, s) for what, s in rows), ""]
    return "\n".join(lines).rstrip()


def _row(what: str, s: Sum | None) -> str:
    if s is None:
        return f"{'':<20}{'runs':>6}{'read':>9}{'cached':>9}{'written':>9}{'hours':>8}"
    # A part of the runs says nothing about all of them.
    cached = "?" if s.unknown or not s.read else f"{100 * s.cached // s.read} %"
    return (
        f"{what:<20}{s.runs:>6}{short(s.read):>9}{cached:>9}{short(s.written):>9}"
        f"{s.seconds / 3600:>8.1f}"
    )


def short(tokens: int) -> str:
    if tokens >= 1_000_000:
        return f"{tokens / 1_000_000:.1f} M"
    return f"{tokens / 1000:.0f} k" if tokens >= 1000 else str(tokens)
