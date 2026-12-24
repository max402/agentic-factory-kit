from afk.domain.lifecycle import State
from afk.domain.priority import (
    open_blockers,
    order_problems,
    queue_key,
    ready_queue,
    settle_priorities,
    waits_for,
)
from afk.domain.tickets import Kind, Priority, Ticket


def ticket(
    number: int,
    priority: Priority = Priority.P1,
    *blocked_by: int,
    infrastructure: bool = False,
    state: State = State.READY,
    order: int | None = None,
    kind: Kind = Kind.FEATURE,
) -> Ticket:
    return Ticket(
        number=number,
        title=f"T{number}",
        kind=kind,
        state=state,
        blocked_by=frozenset(blocked_by),
        infrastructure=infrastructure,
        priority=priority,
        order=order,
    )


def board(*tickets: Ticket) -> dict[int, Ticket]:
    return {t.number: t for t in tickets}


def test_p0_is_infrastructure_only_and_blockers_are_as_urgent() -> None:
    settled, notes = settle_priorities(
        board(
            ticket(1, Priority.P0),
            ticket(2, Priority.P2, infrastructure=True),
            ticket(3, Priority.P2),
            ticket(4, Priority.P1, 3),
        )
    )
    assert [settled[n].priority.name for n in (1, 2, 3, 4)] == ["P1", "P0", "P1", "P1"]
    assert notes == [
        "1: P0 -> P1 (P0 is for infrastructure only)",
        "2: P2 -> P0 (P0 is for infrastructure only)",
    ]


def test_urgency_goes_through_a_chain_and_survives_a_cycle() -> None:
    settled, _ = settle_priorities(
        board(
            ticket(1, Priority.P1, 2),
            ticket(2, Priority.P3, 3),
            ticket(3, Priority.P2, 1),
            ticket(4, Priority.P3),
        )
    )
    assert [settled[n].priority.name for n in (1, 2, 3, 4)] == ["P1", "P1", "P1", "P3"]


def test_product_work_that_infrastructure_waits_for_becomes_p1_not_p0() -> None:
    settled, _ = settle_priorities(
        board(ticket(1, Priority.P0, 2, infrastructure=True), ticket(2, Priority.P2))
    )
    assert settled[2].priority is Priority.P1


def test_infrastructure_must_not_wait_for_product_work() -> None:
    # Seen for real: a CI job waited for the very tickets that needed it as proof.
    bad = order_problems(board(ticket(73), ticket(74, Priority.P0, 73, infrastructure=True)))
    assert "product work (73)" in bad[74]
    good = board(ticket(73, Priority.P1, 74), ticket(74, Priority.P0, infrastructure=True))
    assert order_problems(good) == {}


def test_a_cycle_is_found_and_ends() -> None:
    cycle = board(ticket(1, Priority.P1, 2), ticket(2, Priority.P1, 1))
    assert set(order_problems(cycle)) == {1, 2}
    chain = board(ticket(1, Priority.P1, 2), ticket(2, Priority.P1, 3), ticket(3))
    assert waits_for(chain, 1) == {2, 3}


def test_the_queue_goes_by_priority_then_order_then_age() -> None:
    tickets = [
        ticket(5),
        ticket(4, order=20),
        ticket(3, order=10),
        ticket(2),
        ticket(9, Priority.P0, infrastructure=True),
        ticket(1, Priority.P2, order=1),
    ]
    assert [t.number for t in sorted(tickets, key=queue_key)] == [9, 3, 4, 2, 5, 1]


def test_only_ready_tickets_without_open_blockers_can_start() -> None:
    tickets = board(
        ticket(1, state=State.MERGING),
        ticket(2, state=State.VERIFYING),
        ticket(3, state=State.CANCELLED),
        ticket(4, Priority.P1, 1, 2),
        ticket(5, Priority.P1, 2, 3),
        ticket(6, kind=Kind.EPIC),
        ticket(7, state=State.PARKED),
        ticket(8, Priority.P1, 99),
    )
    assert open_blockers(tickets[4], tickets) == [1]
    # A blocker nobody knows is not a finished one.
    assert open_blockers(tickets[8], tickets) == [99]
    assert [t.number for t in ready_queue(tickets)] == [5]
