"""Which ticket goes first.

P0 is infrastructure only (CI, test tooling: what other tickets need as proof). Product work starts
at P1.
"""

from collections.abc import Collection, Mapping
from dataclasses import replace

from afk.domain.lifecycle import UNBLOCKS, State
from afk.domain.tickets import Kind, Priority, Ticket


def queue_key(ticket: Ticket) -> tuple[Priority, bool, int, int]:
    """By priority, then by order, then the oldest. A ticket without an order goes after those."""
    return (ticket.priority, ticket.order is None, ticket.order or 0, ticket.number)


def open_blockers(ticket: Ticket, tickets: Mapping[int, Ticket]) -> list[int]:
    """What the ticket still waits for. A blocker nobody knows counts as open."""
    return sorted(
        n for n in ticket.blocked_by if n not in tickets or tickets[n].state not in UNBLOCKS
    )


def ready_queue(tickets: Mapping[int, Ticket]) -> list[Ticket]:
    """The tickets that can start now, the first one first."""
    return sorted(
        (
            t
            for t in tickets.values()
            if t.state is State.READY and t.kind is not Kind.EPIC and not open_blockers(t, tickets)
        ),
        key=queue_key,
    )


def settle_priorities(tickets: Mapping[int, Ticket]) -> tuple[dict[int, Ticket], list[str]]:
    """Priorities that can work, and notes on the ones that were wrong.

    A ticket that blocks a more urgent one is as urgent, but never P0 unless it is infrastructure.
    """
    out, notes = dict(tickets), []
    for n, t in tickets.items():
        want = Priority.P0 if t.infrastructure else max(t.priority, Priority.P1)
        if want != t.priority:
            notes.append(f"{n}: {t.priority.name} -> {want.name} (P0 is for infrastructure only)")
            out[n] = replace(t, priority=want)
    # Each ticket hands its priority to what it waits for; the most urgent ones first, so that
    # nothing has to be visited twice.
    for n in sorted(out, key=lambda n: out[n].priority):
        urgency = max(out[n].priority, Priority.P1)
        for b in waits_for(out, n):
            if b in out and urgency < out[b].priority:
                out[b] = replace(out[b], priority=urgency)
    return out, notes


def waits_for(tickets: Mapping[int, Ticket], number: int) -> set[int]:
    """Everything a ticket waits for, directly or through others."""
    seen: set[int] = set()
    todo: list[int] = [*tickets[number].blocked_by]
    while todo:
        b = todo.pop()
        if b not in seen:
            seen.add(b)
            todo += tickets[b].blocked_by if b in tickets else ()
    return seen


def order_problems(tickets: Mapping[int, Ticket]) -> dict[int, str]:
    """Why the place of a ticket cannot work, by ticket."""
    out = {}
    for n, t in tickets.items():
        late = [b for b in sorted(t.blocked_by) if b in tickets and not tickets[b].infrastructure]
        if n in waits_for(tickets, n):
            out[n] = "is blocked by itself through its dependencies"
        elif t.infrastructure and late:
            out[n] = (
                f"infrastructure waits for product work ({_listed(late)}): start it with what "
                "exists today, or it is product work itself"
            )
    return out


def _listed(numbers: Collection[int]) -> str:
    return ", ".join(str(n) for n in numbers)
