"""What the owner says about a decision, and what follows from it."""

from dataclasses import replace

from afk.board.store import Board, BoardError, Decision
from afk.domain.history import Grant, OwnerAnswered, add_up
from afk.domain.lifecycle import State
from afk.domain.planner import CANNOT_UNDO
from afk.domain.tickets import Ticket

OWNER = "owner"
AT_WORK = {State.BUILDING, State.CHECKING, State.REVIEWING, State.REPAIRING, State.MERGING}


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
        if ticket.state not in {State.DONE, State.VERIFYING}:
            return "saved in the history of the ticket"
        story = f"The owner changed a decision: {old.question} Now: {to}. {words}".strip()
        follow = Ticket(0, f"{to} ({ticket.title})", story=story, discovered_from=old.ticket)
        new = board.add(follow, OWNER, words)
        board.move(new, State.SHAPING, OWNER, "the owner wants it")
        return f"saved, ticket {new} changes it"
