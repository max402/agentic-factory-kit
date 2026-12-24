"""What the owner says about a decision, and what follows from it."""

from dataclasses import replace

from afk.board.store import Board, BoardError, Decision, Link
from afk.domain.history import Grant, OwnerAnswered, add_up
from afk.domain.lifecycle import FINISHED, UNBLOCKS, State
from afk.domain.planner import CANNOT_UNDO
from afk.domain.tickets import Detail, Kind, Ticket

OWNER = "owner"
AT_WORK = {State.BUILDING, State.CHECKING, State.REVIEWING, State.REPAIRING, State.MERGING}


def move(board: Board, number: int, to: State, who: str, why: str = "") -> None:
    """A ticket that was put aside gets a new round. Else it would be put aside again at once."""
    with board.write():
        aside, history = board.ticket(number).state is State.PARKED, board.history(number)
        if aside and to is State.READY and add_up(history).commit:
            to = State.CHECKING  # it is built already and goes on from there
        board.move(number, to, who, why)
        if aside and to not in FINISHED and history:
            board.happened(number, who, OwnerAnswered(Grant.FRESH_BUDGET), why)


def decision(board: Board, number: int) -> Decision:
    found = next((d for d in board.decisions() if d.number == number), None)
    if not found:
        raise BoardError(f"there is no decision {number}")
    return found


def approve(board: Board, number: int, words: str = "") -> str:
    """Counts for this one step and this one commit."""
    asked = decision(board, number)
    if asked.state != "waiting" or asked.ticket is None:
        raise BoardError(f"decision {number} does not wait for an answer")
    if add_up(board.history(asked.ticket)).commit != asked.commit:
        raise BoardError(f"the change is another one since decision {number}; afk will ask again")
    grant = Grant.ALLOW if CANNOT_UNDO in asked.question else Grant.ACCEPT
    with board.write():
        chosen = replace(asked, state="approved", chosen="merge it", words=words)
        board.put_decision(chosen, OWNER)
        board.happened(asked.ticket, OWNER, OwnerAnswered(grant), words)
    return "approved, the next round merges it"


def change(board: Board, number: int, to: str, words: str = "") -> str:
    """Anything but a yes. Work that is not merged goes back, merged work gets a new ticket."""
    old = decision(board, number)
    with board.write():
        board.put_decision(replace(old, state="changed", chosen=to, words=words), OWNER)
        if old.ticket is None:
            return "saved"
        ticket = board.ticket(old.ticket)
        if ticket.state in AT_WORK and add_up(board.history(old.ticket)).commit:
            wants = f"The owner decided about '{old.question}': {to}. {words}".strip()
            event = OwnerAnswered(Grant.SEND_BACK)
            board.happened(old.ticket, OWNER, event, words, settle=[wants])
            return "saved, the change goes back to be repaired"
        if ticket.state is State.CANCELLED:
            return f"saved, ticket {_again(board, ticket, to, words)} takes it up again"
        if ticket.state not in {State.DONE, State.VERIFYING}:
            return "saved in the history of the ticket"
        story = f"The owner changed a decision: {old.question} Now: {to}. {words}".strip()
        follow = Ticket(0, f"{to} ({ticket.title})", story=story, discovered_from=old.ticket)
        new = board.add(follow, OWNER, words)
        board.move(new, State.SHAPING, OWNER, "the owner wants it")
        waiting = _pause(board, ticket, new, story)
    paused = f"; {', '.join(map(str, waiting))} wait for it" if waiting else ""
    return f"saved, ticket {new} changes it{paused}"


def _again(board: Board, old: Ticket, to: str, words: str) -> int:
    """A dropped ticket has ended, with its budget, so a new one does it."""
    detail = Detail("The owner wants it after all", f"{to}. {words}".strip())
    epic = board.ticket(old.part_of) if old.part_of else None
    new = board.add(
        replace(
            old, state=State.IDEA, details=(*old.details, detail), open_questions=(),
            discovered_from=old.number,
            part_of=old.part_of if epic and epic.state not in FINISHED else None,
        ),
        OWNER,
        words,
    )  # fmt: skip
    board.move(new, State.SHAPING, OWNER, "the owner wants it after all")
    return new


def _pause(board: Board, changed: Ticket, new: int, story: str) -> list[int]:
    """What builds on the changed ticket and is not merged waits for the new one."""
    tickets = board.tickets()
    done, up = {changed.number}, changed.part_of
    while up is not None:  # whoever waited for the whole waited for this part of it
        done.add(up)
        up = tickets[up].part_of
    found = {n for n, t in tickets.items() if t.blocked_by & done and t.state not in UNBLOCKS}
    while more := {n for n, t in tickets.items() if t.part_of in found} - found:
        found |= more
    waiting = []
    for n in sorted(found - {new}):
        ticket = tickets[n]
        if ticket.kind is Kind.EPIC or ticket.state in UNBLOCKS:
            continue
        board.link(n, Link.BLOCKED_BY, new, OWNER, "it builds on what changes")
        told = Detail("Something that this builds on has changed", f"{story} Ticket {new} does it.")
        board.edit(n, {"details": (*ticket.details, told)}, OWNER, "a decision has changed")
        if ticket.state in AT_WORK and add_up(board.history(n)).commit:
            event = OwnerAnswered(Grant.SEND_BACK)
            board.happened(n, OWNER, event, "a decision has changed", settle=[f"Fit it: {story}"])
        waiting.append(n)
    return waiting
