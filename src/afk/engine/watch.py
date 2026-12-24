"""What afk would do now. Starts nothing and writes nothing."""

from collections.abc import Callable
from dataclasses import dataclass, field

from afk.board.store import why_not_ready
from afk.domain.lifecycle import FINISHED, Role, State
from afk.domain.planner import ACTIONS, Action
from afk.domain.staffing import for_level, ranked
from afk.domain.tickets import Kind
from afk.engine.crew import Crew
from afk.engine.loop import WORDS, Loop

ELSEWHERE = {State.CHECKING, State.REVIEWING, State.REPAIRING, State.MERGING, State.VERIFYING}


@dataclass
class Forecast:
    starts: list[tuple[int, str]] = field(default_factory=list)  # in this order
    waits: list[tuple[int, str]] = field(default_factory=list)
    elsewhere: list[tuple[int, str]] = field(default_factory=list)  # others work on it


def forecast(loop: Loop, crew: Crew) -> Forecast:
    out, tickets, found = Forecast(), loop.board.tickets(), {t.number: s for t, s in loop.queue()}
    offers = crew.offers(crew.project.agents.values())
    taken: dict[str, int] = {}  # file -> the ticket that would change it first
    for number, step in found.items():
        ticket = tickets[number]
        if ticket.state in ELSEWHERE and not loop.board.history(number):
            continue
        if step.action is Action.BUILD:
            if before := next((taken[f] for f in ticket.files if f in taken), None):
                out.waits.append((number, f"changes the same files as {loop.name(before)}"))
                continue
            taken |= dict.fromkeys(ticket.files, number)
        role = ACTIONS[step.action][0]
        level = 1
        if step.action is Action.BUILD:
            devs, seniors = (crew.fit(r) for r in (Role.DEV, Role.SENIOR_DEV))
            senior, level = for_level(devs, seniors, ticket.level or 1)
            role = Role.SENIOR_DEV if senior else Role.DEV
        agents = crew.fit(role, level) if role else []
        free = ranked(agents, offers)
        blocked = "; ".join(f"{a.name}: {offers[a.name].blocked}" for a in agents)
        who = free[0].name if free else blocked or f"nobody for {role} at level {level}"
        what = WORDS.get(step.action, step.action)
        lacks = (
            f", because {'; '.join(why_not_ready(ticket))}" if step.action is Action.SHAPE else ""
        )
        out.starts.append((number, f"{what} by {who}{lacks}"))
    told = {n for n, _ in out.starts + out.waits}
    for number, ticket in tickets.items():
        done = ticket.state in FINISHED | {State.PARKED} or ticket.kind is Kind.EPIC
        if done or number in told:
            continue
        if ticket.state in ELSEWHERE and not loop.board.history(number):
            out.elsewhere.append((number, f"{ticket.state}, and afk did not begin it"))
        else:
            out.waits.append((number, loop.why(number)))
    return out


def forecast_words(f: Forecast, name: Callable[[int], str], title: Callable[[int], str]) -> str:
    parts = [
        ("Would start now, in this order as places get free", f.starts),
        ("Would wait", f.waits),
        ("Left alone", f.elsewhere),
    ]
    return "\n\n".join(
        f"{head} ({len(rows)})\n"
        + "\n".join(f"  {name(n)}  {title(n)}\n      {why}" for n, why in rows)
        for head, rows in parts
        if rows
    )
