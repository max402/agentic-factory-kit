from afk.domain.lifecycle import State
from afk.domain.milestones import milestones
from afk.domain.tickets import Kind, Ticket

DAY = 86400.0


def board(*tickets: Ticket) -> dict[int, Ticket]:
    return {t.number: t for t in tickets}


def part(number: int, of: int, state: State = State.READY) -> Ticket:
    return Ticket(number, f"Part {number}", state=state, part_of=of)


def test_only_the_tickets_at_the_ends_count() -> None:
    tickets = board(
        Ticket(1, "Offline", Kind.EPIC, State.SHAPING),
        part(2, 1, State.DONE),
        Ticket(3, "Search", Kind.EPIC, State.SHAPING, part_of=1),
        part(4, 3),
        part(5, 3, State.CANCELLED),
        Ticket(6, "Over", Kind.EPIC, State.DONE),
        Ticket(7, "Alone"),
    )
    (only,) = milestones(tickets, {2: 0}, DAY)
    assert (only.number, only.done, only.total, only.expected) == (1, 1, 2, None)


def test_the_date_follows_from_its_own_speed() -> None:
    done = [part(n, 1, State.DONE) for n in (2, 3, 4)]
    tickets = board(Ticket(1, "Offline", Kind.EPIC), *done, part(5, 1), part(6, 1))
    now = 100 * DAY
    at = {2: now - 6 * DAY, 3: now - 3 * DAY, 4: now - DAY}
    assert milestones(tickets, at, now)[0].expected == now + 4 * DAY
    # A fast first hour does not promise the rest within minutes.
    at = dict.fromkeys((2, 3, 4), now - 60)
    assert milestones(tickets, at, now)[0].expected == now + 2 * DAY / 3
    assert milestones(tickets, dict.fromkeys((2, 3, 4), now - 30 * DAY), now)[0].expected is None


def test_epics_that_hold_each_other_do_not_hang() -> None:
    tickets = board(
        Ticket(1, "A", Kind.EPIC), Ticket(2, "B", Kind.EPIC, part_of=3),
        Ticket(3, "C", Kind.EPIC, part_of=2), part(4, 1),
    )  # fmt: skip
    assert [p.number for p in milestones(tickets, {}, 0)] == [1]
