"""What each screen of the dashboard shows, as data. Only reads."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from afk.board.store import DECISION, HISTORY, Board, BoardError, Decision, Entry, Talk
from afk.domain.lifecycle import FINISHED, Role, State
from afk.domain.milestones import milestones
from afk.domain.staffing import Candidate
from afk.domain.tickets import Kind, Ticket
from afk.engine.around import Around, Plan, blocked, role_of, runner
from afk.engine.report import MARK, OWNER, Report, collect

DAY = 86400.0
DAYS = 14  # that the results look back
RUNS = {"ran", "wasted"}
SAME_MOMENT = 2.0  # seconds; a change and its new ticket are written together


class Missing(BoardError):
    """There is nothing with this number."""


@dataclass(frozen=True)
class Work:
    """Something that runs now."""

    ticket: Ticket
    action: str
    agent: str = ""  # empty: afk itself, or the agent has not started yet
    role: str = ""
    begun: float = 0


@dataclass(frozen=True)
class Changed:
    """A decision that the owner has changed."""

    decision: Decision
    at: float
    follow: Ticket | None = None  # the new ticket, if the work was merged already


@dataclass(frozen=True)
class Head:
    """At the top of every screen."""

    around: Around
    agents: int
    waiting: int


@dataclass(frozen=True)
class Today:
    report: Report
    working: list[Work]
    changed: list[Changed]
    expected_before: Mapping[int, float | None]  # the milestones' dates as of yesterday
    talk: Talk | None  # the last one


@dataclass(frozen=True)
class DecisionScreen:
    decision: Decision
    ticket: Ticket | None
    changed: Changed | None


@dataclass(frozen=True)
class Idle:
    agent: str
    roles: list[str]
    why: str  # empty: there is nothing to do


@dataclass(frozen=True)
class Factory:
    working: list[Work]
    idle: list[Idle]
    queue: list[tuple[Ticket, str]]
    plans: tuple[Plan, ...]
    waiting: list[Decision]


@dataclass(frozen=True)
class Card:
    ticket: Ticket
    epic: Ticket | None
    working: bool
    asks: bool  # waits for the owner


@dataclass(frozen=True)
class BoardScreen:
    epics: list[Ticket]
    cards: list[Card]
    finished: list[Card]  # since the last talk


@dataclass(frozen=True)
class TicketScreen:
    ticket: Ticket
    why: str
    work: Work | None
    asks: list[Decision]
    decisions: list[Decision]
    waits_for: list[Ticket]
    epic: Ticket | None
    parts: list[Ticket]
    proofs: Mapping[str, str]  # criterion -> what was said about it last
    events: list[Entry]
    tokens: int


@dataclass
class Day:
    day: date
    finished: int = 0
    sent_back: int = 0
    tokens: int = 0
    talked: float = 0  # minutes of the owner's time


@dataclass
class AgentResult:
    name: str
    roles: set[str] = field(default_factory=set)
    runs: int = 0
    wasted: int = 0
    seconds: float = 0
    tokens: int = 0


@dataclass(frozen=True)
class Results:
    days: list[Day]
    agents: list[AgentResult]
    finished: int
    at_once: int  # of those, how many no review has sent back


def seconds(at: str) -> float:
    return datetime.fromisoformat(at).timestamp()


def head(board: Board, around: Around) -> Head:
    agents = sum(bool(w.agent) for w in working(board, around))
    return Head(around, agents, sum(d.state == "waiting" for d in board.decisions()))


def working(board: Board, around: Around) -> list[Work]:
    tickets, found = board.tickets(), []
    for step in board.steps().values():
        if not step.logs:
            continue
        who, ticket = runner(step), tickets[step.ticket]
        role = role_of(step, who.agent, around.project) if who else ""
        found.append(
            Work(ticket, step.action, who.agent, role, who.begun)
            if who
            else Work(ticket, step.action)
        )
    return found


def today(board: Board, around: Around) -> Today:
    after = board.mark(MARK)
    news = {e.detail["number"] for e in board.news(after)[0] if e.what == DECISION}
    tickets, done_at = as_of(board, around.now - DAY)
    return Today(
        collect(board, after, around.now),
        working(board, around),
        [c for n, c in changes(board).items() if n in news],
        {m.number: m.expected for m in milestones(tickets, done_at, around.now - DAY)},
        next(reversed(board.talks()), None),
    )


def changes(board: Board) -> dict[int, Changed]:
    """By the number of the decision. afk also marks some as changed, when it asks again."""
    tickets = board.tickets()
    decisions = {d.number: d for d in board.decisions()}
    found: dict[int, Changed] = {}
    for e in board.noted(DECISION, "created"):
        if e.who != OWNER:
            continue
        if e.what == DECISION:
            number = int(str(e.detail["number"]))
            if e.detail["state"] == "changed":
                found[number] = Changed(decisions[number], seconds(e.at))
            else:
                found.pop(number, None)
            continue
        for number, c in found.items():
            source, new = c.decision.ticket, tickets[e.ticket]
            soon = 0 <= seconds(e.at) - c.at <= SAME_MOMENT
            if source and new.discovered_from == source and soon and not c.follow:
                found[number] = replace(c, follow=new)
    return found


def as_of(board: Board, moment: float) -> tuple[dict[int, Ticket], dict[int, float]]:
    """The tickets with the states they had then, and when those that were done got done."""
    tickets, done_at = board.tickets(), dict[int, float]()
    before: dict[int, State] = {}
    for e in board.noted("created", "moved", "edited", "imported again"):
        at, state = seconds(e.at), e.detail.get("state")
        if e.what == "created" and at > moment:
            tickets.pop(e.ticket, None)
        elif isinstance(state, list):
            if at > moment:
                before.setdefault(e.ticket, State(state[0]))
            elif state[-1] == State.DONE:
                done_at[e.ticket] = at
    # A link to a ticket that did not exist yet leads nowhere.
    return {
        n: replace(
            t,
            state=before.get(n, t.state),
            part_of=t.part_of if t.part_of in tickets else None,
        )
        for n, t in tickets.items()
    }, done_at


def decision(board: Board, number: int) -> DecisionScreen:
    found = next((d for d in board.decisions() if d.number == number), None)
    if not found:
        raise Missing(f"there is no decision {number}")
    ticket = board.ticket(found.ticket) if found.ticket else None
    return DecisionScreen(found, ticket, changes(board).get(number))


def factory(board: Board, around: Around) -> Factory:
    now = working(board, around)
    busy, running = {w.agent for w in now}, {w.ticket.number for w in now}
    pools = around.project.roles.items()
    idle = [
        Idle(name, [r.value for r, pool in pools if _has(pool, name)], blocked(agent, around))
        for name, agent in around.project.agents.items()
        if name not in busy
    ]
    queue = around.loop.queue() if around.loop else []
    return Factory(
        now,
        idle,
        [(t, s.action.value) for t, s in queue if t.number not in running],
        around.plans,
        [d for d in board.decisions() if d.state == "waiting"],
    )


def _has(pool: Iterable[Candidate], name: str) -> bool:
    return any(c.name == name for c in pool)


def tickets(board: Board) -> BoardScreen:
    all_, steps, after = board.tickets(), board.steps(), board.mark(MARK)
    asked = {d.ticket for d in board.decisions() if d.state == "waiting"}
    lately = {e.ticket for e in board.news(after)[0] if e.what == "moved"}

    def card(t: Ticket) -> Card:
        step = steps.get(t.number)
        return Card(t, top(all_, t), bool(step and step.logs), t.number in asked)

    real = [t for t in all_.values() if t.kind is not Kind.EPIC]
    return BoardScreen(
        [
            t
            for t in all_.values()
            if t.kind is Kind.EPIC and t.part_of is None and t.state not in FINISHED
        ],
        [card(t) for t in real if t.state not in FINISHED],
        [card(t) for t in real if t.state is State.DONE and t.number in lately],
    )


def top(tickets: Mapping[int, Ticket], ticket: Ticket) -> Ticket | None:
    """The milestone it belongs to."""
    up, found = ticket.part_of, None
    while up is not None:
        found = tickets[up]
        up = found.part_of
    return found


def ticket(board: Board, around: Around, number: int) -> TicketScreen:
    all_, events = board.tickets(), board.events(number)
    if number not in all_:
        raise Missing(f"there is no ticket {number}")
    this = all_[number]
    asked = [d for d in board.decisions() if d.ticket == number]
    resting = this.state in FINISHED or this.kind is Kind.EPIC
    return TicketScreen(
        this,
        around.loop.why(number) if around.loop and not resting else "",
        next((w for w in working(board, around) if w.ticket.number == number), None),
        [d for d in asked if d.state == "waiting"],
        [d for d in asked if d.state != "waiting"],
        [all_[n] for n in sorted(this.blocked_by) if all_[n].state not in FINISHED],
        all_[this.part_of] if this.part_of is not None else None,
        [t for t in all_.values() if t.part_of == number],
        _proofs(events),
        events,
        sum(_tokens(e) for e in events if e.what in RUNS),
    )


def _proofs(events: Iterable[Entry]) -> dict[str, str]:
    found: dict[str, str] = {}
    for e in events:
        said = e.detail.get("answers") if e.what == HISTORY else None
        texts = said if isinstance(said, list) else []
        if e.what in {"proven", "unproven"}:
            texts = [e.why]
        for text in map(str, texts):
            name = text.split(":")[0].split(" ")[0]
            rest = text[len(name) :].removeprefix(":").strip()
            found[name] = f"proven after the merge: {rest}" if e.what == "proven" else rest
    return found


def _tokens(run: Entry) -> int:
    used = run.detail.get("tokens")
    return sum(int(n) for n in used if n) if isinstance(used, list) else 0


def results(board: Board, around: Around) -> Results:
    last = datetime.fromtimestamp(around.now).astimezone().date()
    days = {d: Day(d) for d in (last - timedelta(days=n) for n in reversed(range(DAYS)))}
    agents: dict[str, AgentResult] = {}
    done, back = set[int](), set[int]()
    for e in board.noted("moved", HISTORY, *RUNS):
        day = days.get(datetime.fromisoformat(e.at).astimezone().date())
        if e.what == HISTORY and sent_back(e):
            back.add(e.ticket)
            if day:
                day.sent_back += 1
        if not day:
            continue
        state = e.detail.get("state")
        if e.what == "moved" and isinstance(state, list) and state[-1] == State.DONE:
            day.finished += 1
            done.add(e.ticket)
        if e.what in RUNS:
            day.tokens += _tokens(e)
            _count(agents.setdefault(e.who, AgentResult(e.who)), e)
    for talk in board.talks():
        if day := days.get(datetime.fromisoformat(talk.at).astimezone().date()):
            day.talked += talk.minutes or 0
    order = sorted(agents.values(), key=lambda a: -a.runs)
    return Results(list(days.values()), order, len(done), len(done - back))


def _count(agent: AgentResult, run: Entry) -> None:
    agent.roles.add(str(run.detail.get("role", Role.DEV.value)))
    agent.runs += 1
    agent.wasted += run.what == "wasted"
    agent.seconds += float(str(run.detail.get("seconds") or 0))
    agent.tokens += _tokens(run)


def sent_back(entry: Entry) -> bool:
    """A review that asked for a repair."""
    event = entry.detail.get("event")
    if not isinstance(event, dict):
        return False
    if event.get("type") == "ArchitectReviewed":
        return not event["approved"]
    return event.get("type") == "Reviewed" and event["verdict"] in {
        "changes_requested",
        "senior",
        "owner",
    }
