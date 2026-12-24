"""Ready means ready: what a script checks before a ticket can start."""

import re
from collections.abc import Collection
from dataclasses import dataclass

from afk.domain.proofs import proof_problems, says_after_merge
from afk.domain.tickets import Kind, Method, Size, Ticket

MAX_CRITERIA = 7
_SHORTEST_STORY = 20

# A whole class of inputs that no change can ever be shown to meet, so every review finds one more.
_ENDLESS = re.compile(
    r"\b(any|every|all|arbitrary)\s+(valid\s+|possible\s+|other\s+|well-formed\s+)?"
    r"(inputs?|values?|metadata|responses?|payloads?|json|body|bodies)\b",
    re.IGNORECASE,
)
# The same without "every": fine as soon as a concrete case stands next to it.
_CLASS_OF_INPUT = re.compile(
    r"\b(valid|unknown|ignored|unconsumed|arbitrary|extra|unexpected|well-formed)\s+(\w+\s+)?"
    r"(metadata|inputs?|fields|values|responses|payloads|properties|keys|data|hosts?|hostnames?"
    r"|urls?|ports?|addresses|json)\b",
    re.IGNORECASE,
)
_CONCRETE = re.compile(r"[0-9`\"'\u201c]|->|\u2192")
_BY_HAND = re.compile(
    r"\b(?:manually\s+(?:verify|check|test|inspect|confirm|open|run)"
    r"|manual\s+(?:browser|ui|simulator|emulator|acceptance|verification|check|testing|qa)"
    r"|human\s+(?:check|verification|browser|test)"
    r"|open\s+in\s+(?:a\s+|the\s+)?(?:desktop|real|local|owner'?s)\s+browser"
    r"|on\s+(?:the\s+)?owner'?s\s+mac)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Builder:
    """What an agent that writes code can take."""

    level: int
    max_size: Size


def readiness_problems(
    ticket: Ticket, builders: Collection[Builder], profiles: Collection[str] = ()
) -> list[str]:
    """Why the ticket cannot become `ready`; empty when it can.

    `builders` are the configured agents, `profiles` the project's QA profiles.
    """
    if ticket.kind is Kind.EPIC:
        return ["an epic is not built itself, its tickets are"]
    out = []
    if len(ticket.story.strip()) < _SHORTEST_STORY:
        out.append("the goal is missing")
    if not any(x.strip() for x in ticket.out_of_scope):
        out.append("nothing is named as out of scope")
    if ticket.open_questions:
        out.append("open questions for the owner")
    if ticket.number in ticket.blocked_by:
        out.append("is blocked by itself")
    return out + _criteria_problems(ticket, profiles) + _agent_problems(ticket, builders)


def _criteria_problems(ticket: Ticket, profiles: Collection[str]) -> list[str]:
    if not 1 <= len(ticket.criteria) <= MAX_CRITERIA:
        return [f"has {len(ticket.criteria)} acceptance criteria, needs 1 to {MAX_CRITERIA}"]
    out = proof_problems(ticket.criteria, profiles)
    ids = [c.id for c in ticket.criteria]
    out += [f"{i}: the number is used twice" for i in dict.fromkeys(ids) if ids.count(i) > 1]
    for c in ticket.criteria:
        if _is_endless(c.text):
            out.append(f"{c.id}: is open-ended; list concrete cases instead")
        if _BY_HAND.search(c.text) and not says_after_merge(c.text):
            out.append(f"{c.id}: can only be checked by hand; name an automated test")
    late = [c for c in ticket.criteria if c.proof and c.proof.method is Method.AFTER_MERGE]
    if len(late) > 1 or len(late) == len(ticket.criteria):
        out.append("more than one criterion for after the merge, or none for before it")
    return out


def _is_endless(text: str) -> bool:
    return bool(
        _ENDLESS.search(text) or (_CLASS_OF_INPUT.search(text) and not _CONCRETE.search(text))
    )


def _agent_problems(ticket: Ticket, builders: Collection[Builder]) -> list[str]:
    out = []
    if ticket.size is None:
        out.append("no size")
    if ticket.level is None:
        out.append("no level")
    if ticket.size is None or ticket.level is None:
        return out
    if not any(b.level >= ticket.level and b.max_size >= ticket.size for b in builders):
        return [f"no configured agent takes size {ticket.size.name} at level {ticket.level}"]
    return []
