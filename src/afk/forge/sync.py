"""Between the board and GitHub: the import, and what the mirror would send."""

import difflib
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace

from afk.board.store import Board, BoardError, Entry, Link, Mirror, links_of, why_not_ready
from afk.domain.lifecycle import FINISHED, State
from afk.domain.tickets import Detail, Kind, Ticket
from afk.forge.github import Issue
from afk.forge.text import MANAGED_LABELS, Face, face, parse, private_parts

WHO = "import"
_WAITING = {"needs-owner": "for the owner", "needs-detail": "for more detail from the owner"}
_MARK = re.compile(r"\n*<!-- afk:(\S+)-(\d+) ([0-9a-f]{64}) -->\s*$")
_CLOSED = {"NOT_PLANNED": State.CANCELLED, "DUPLICATE": State.DUPLICATE}


@dataclass
class ImportReport:
    """Everything by ticket number, unless it says otherwise."""

    new: list[int] = field(default_factory=list)
    updated: dict[int, list[str]] = field(default_factory=dict)
    kept: list[int] = field(default_factory=list)  # changed on the board, so left alone
    # Kept as they are although GitHub says something else as well.
    conflicts: dict[int, str] = field(default_factory=dict)
    taken: dict[int, str] = field(default_factory=dict)  # what others did with an issue
    notes: dict[int, list[str]] = field(default_factory=dict)
    not_ready: dict[int, list[str]] = field(default_factory=dict)
    states: dict[str, int] = field(default_factory=dict)


def import_issues(board: Board, issues: Sequence[Issue], levels: Mapping[str, int]) -> ImportReport:
    """Brings the board to where GitHub is. A second run changes nothing."""
    report = ImportReport()
    with board.write():
        ours = {m.issue: m for m in board.mirrors().values()}
        marked = {i.number for i in issues if _MARK.search(i.body)}  # afk's own copies
        own = {n for n in board.changed_by_others(WHO) if not only_got_proofs(board.events(n))}
        numbers = {issue: mirror.ticket for issue, mirror in ours.items()}
        for issue in sorted(issues, key=lambda i: i.number):
            if issue.number not in numbers and issue.number not in marked:
                numbers[issue.number] = _add(board, issue, levels, report)
        own |= {numbers[i] for i in marked if i in numbers}
        issues = [i for i in issues if i.number in numbers]
        report.taken = catch_up(board, [i for i in issues if numbers[i.number] in own])
        for issue in issues:
            number = numbers[issue.number]
            if number in own:
                report.kept.append(number)
                if issue.open and ours[issue.number].seen != seen(issue):
                    report.conflicts[number] = "the issue has changed on GitHub as well"
            else:
                _update(board, number, issue, levels, report)
        _relink(board, [i for i in issues if numbers[i.number] not in own], numbers, report)
        _agree(board, {numbers[i.number]: i for i in issues if numbers[i.number] not in own})
        for ticket in board.tickets().values():
            report.states[ticket.state] = report.states.get(ticket.state, 0) + 1
            if ticket.state is State.SHAPING and ticket.kind is not Kind.EPIC:
                report.not_ready[ticket.number] = why_not_ready(ticket)
    return report


def catch_up(board: Board, issues: Sequence[Issue]) -> dict[int, str]:
    """Takes over what others did with the issues of known tickets, and nothing else of them.

    Otherwise afk would build what is done, or what somebody has in work.
    """
    done: dict[int, str] = {}
    by_number = {i.number: i for i in issues}
    with board.write():
        tickets = board.tickets()
        for number, mirror in board.mirrors().items():
            issue, ticket = by_number.get(mirror.issue), tickets[number]
            if issue is None or ticket.state in FINISHED:
                continue
            state = _taken(issue, ticket, begun=bool(board.history(number)))
            if state is not ticket.state:
                done[number] = f"issue {issue.number} on GitHub: {ticket.state} is now {state}"
                board.place(replace(ticket, state=state), WHO, done[number])
    return done


def _taken(issue: Issue, ticket: Ticket, *, begun: bool) -> State:
    if not issue.open:
        if not begun:
            return _CLOSED.get(issue.reason, State.DONE)
        # A merge of afk closes the issue as well, before the ticket is done.
        ours = ticket.state in {State.MERGING, State.VERIFYING}
        return ticket.state if ours else State.PARKED
    if begun or ticket.kind is Kind.EPIC:
        return ticket.state
    has_pull = "OPEN" in {state for _, state in issue.pulls}
    if has_pull and ticket.state in {State.IDEA, State.SHAPING, State.READY}:
        return State.CHECKING
    if ticket.state is State.CHECKING and not has_pull:  # it was given up, or merged
        return _state(issue, ticket)
    return ticket.state


def only_got_proofs(events: Sequence[Entry]) -> bool:
    """Nobody but the import has done more than add proofs, so the ticket still follows GitHub."""
    others = [e for e in events if e.who != WHO]
    if {e.what for e in others} - {"ran", "failed", "away", "unprovable", "edited", "moved"}:
        return False
    for e in others:
        if e.what == "moved" and e.detail.get("state") != [State.SHAPING, State.READY]:
            return False
        if e.what == "edited" and (set(e.detail) != {"criteria"} or not _same_words(e.detail)):
            return False
    return any(e.what in {"edited", "unprovable"} for e in others)


def _same_words(detail: Mapping[str, object]) -> bool:
    change = detail["criteria"]
    assert isinstance(change, list)  # noqa: S101  the board writes it as before and after
    before, after = ([(c["id"], c["text"]) for c in side] for side in change)
    return before == after


def _with_proofs(new: Ticket, old: Ticket) -> Ticket:
    """The proofs that the board has beyond GitHub, as long as the words are the same."""
    known = {(c.id, c.text): c.proof for c in old.criteria}
    return replace(
        new,
        criteria=tuple(
            replace(c, proof=c.proof or known.get((c.id, c.text))) for c in new.criteria
        ),
    )


def _add(board: Board, issue: Issue, levels: Mapping[str, int], report: ImportReport) -> int:
    number = board.add(_ticket(issue, levels)[0], WHO, f"GitHub issue {issue.number}")
    # The history keeps the issue word for word, with everything that did not become a field.
    original = asdict(issue) | {
        "labels": sorted(issue.labels),
        "blocked_by": sorted(issue.blocked_by),
    }
    board.note(number, WHO, "original", detail=original)
    report.new.append(number)
    return number


def _update(
    board: Board, number: int, issue: Issue, levels: Mapping[str, int], report: ImportReport
) -> None:
    old = board.ticket(number)
    new, notes = _ticket(issue, levels)
    # A closed issue comes without its text. What the board has of it stays.
    if issue.open:
        new = _with_proofs(new, old)
        new = replace(new, state=_state(issue, new))
    new = new if issue.open else replace(old, title=new.title, state=new.state, waiting="")
    links = {name: getattr(old, name) for name in ("blocked_by", "part_of", "discovered_from")}
    changed = board.place(replace(new, number=number, **links), WHO, f"GitHub issue {issue.number}")
    if changed and number not in report.new:
        report.updated[number] = changed
    if notes:
        report.notes[number] = notes


def _ticket(issue: Issue, levels: Mapping[str, int]) -> tuple[Ticket, list[str]]:
    """The ticket without its links, and what did not fit."""
    if not issue.open:
        return Ticket(0, issue.title, state=_CLOSED.get(issue.reason, State.DONE)), []
    parsed = parse(issue.body)
    waiting = ", ".join(why for label, why in _WAITING.items() if label in issue.labels)
    ticket = Ticket(
        0,
        issue.title,
        Kind.EPIC if "epic" in issue.labels else Kind.FEATURE,
        waiting=waiting,
        level=max((levels[x] for x in issue.labels if x in levels), default=None),
        **parsed.fields,  # type: ignore[arg-type]
    )
    from_people = [c for c in issue.comments if c.trusted]
    if from_people:
        said = "\n\n".join(f"{c.author}, {c.at[:10]}:\n{c.text}" for c in from_people)
        ticket = replace(ticket, details=(*ticket.details, Detail("Comments", said)))
    if others := len(issue.comments) - len(from_people):
        plural = "comment" if others == 1 else "comments"
        parsed.notes.append(f"{others} {plural} by bots or strangers only in the history")
    return replace(ticket, state=_state(issue, ticket)), parsed.notes


def _state(issue: Issue, ticket: Ticket) -> State:
    if "parked" in issue.labels:
        return State.PARKED
    pulls = {state for _, state in issue.pulls}
    if "OPEN" in pulls:
        return State.CHECKING
    if "MERGED" in pulls:
        return State.VERIFYING
    ready = not ticket.waiting and not why_not_ready(ticket)
    return State.READY if ready else State.SHAPING


def _relink(
    board: Board, issues: Sequence[Issue], numbers: Mapping[int, int], report: ImportReport
) -> None:
    tickets = board.tickets()
    changed: dict[int, set[str]] = {}
    new = []
    # First everything that is gone, so that a link that was turned around is no circle.
    for issue in (i for i in issues if i.open):
        number = numbers[issue.number]
        want = {(Link.BLOCKED_BY, b) for b in issue.blocked_by | parse(issue.body).blocked_by}
        if issue.parent is not None:
            want.add((Link.PART_OF, issue.parent))
        for _, missing in sorted(w for w in want if w[1] not in numbers):
            report.notes.setdefault(number, []).append(f"issue {missing} is not on the board")
        known = {(kind, numbers[n]) for kind, n in want if n in numbers}
        have = set(links_of(tickets[number]))
        for kind, other in have - known:
            board.unlink(number, kind, other, WHO)
            changed.setdefault(number, set()).add(kind.value)
        new += [(number, kind, other) for kind, other in sorted(known - have)]
    for number, kind, other in new:
        try:
            board.link(number, kind, other, WHO)
            changed.setdefault(number, set()).add(kind.value)
        except BoardError as error:
            report.notes.setdefault(number, []).append(str(error))
    for number, names in changed.items():
        if number not in report.new:
            report.updated[number] = sorted({*report.updated.get(number, []), *names})


def _agree(board: Board, issues: Mapping[int, Issue]) -> None:
    tickets, now = board.tickets(), board.mirrors()
    names = {n: m.issue for n, m in now.items()} | {n: i.number for n, i in issues.items()}
    for number, issue in issues.items():
        mirror = Mirror(
            number, issue.number, face_hash(shown(tickets[number], tickets, names)), seen(issue)
        )
        if now.get(number) != mirror:
            board.agree(mirror)


# ---------------------------------------------------------------------------------- the mirror


@dataclass(frozen=True)
class Sending:
    """One thing the mirror would write."""

    ticket: int
    issue: int | None  # None: a new one
    parts: tuple[str, ...]  # title, body, state, labels
    shown: Face
    diff: str = ""
    private: tuple[str, ...] = ()  # why it is held back
    seen: str = ""  # how the issue was when this was planned
    reason: str | None = None  # why it is closed
    managed: frozenset[str] = frozenset(MANAGED_LABELS)


@dataclass
class MirrorPlan:
    send: list[Sending] = field(default_factory=list)
    edited: list[int] = field(default_factory=list)  # tickets whose issue was changed on GitHub
    unknown: list[int] = field(default_factory=list)  # open issues that no ticket belongs to
    known: list[Mirror] = field(default_factory=list)  # afk wrote it and has not noted it yet


def mark(key: str, ticket: int, shown: Face) -> str:
    return f"<!-- afk:{key}-{ticket} {face_hash(shown)} -->"


def _marked(issue: Issue, key: str) -> tuple[int, bool]:
    """The ticket it was made for, and whether it is still as afk wrote it. 0: not by afk."""
    found = _MARK.search(issue.body)
    if not found or found[1] != key:
        return 0, False
    return int(found[2]), seen(issue) == found[3]


def plan_mirror(board: Board, issues: Sequence[Issue], key: str = "") -> MirrorPlan:
    """What a sync would do. It writes nothing, neither here nor on GitHub."""
    plan = MirrorPlan()
    by_number = {i.number: i for i in issues}
    tickets, mirrors = board.tickets(), board.mirrors()
    of = {m.issue: n for n, m in mirrors.items()}
    for one in issues:
        number, untouched = _marked(one, key)
        if not one.open and one.number in of:  # without its text there is no mark to see
            number = of[one.number]
            untouched = number in tickets and tickets[number].state in FINISHED
            untouched = untouched and tickets[number].title == one.title
        now = mirrors.get(number)
        # Made by afk, but it died before it noted that. A stranger could write the mark as well.
        lost = now is None and one.mine and number in tickets
        late = now and now.issue == one.number and untouched and now.seen != seen(one)
        if lost or late:
            mirrors[number] = Mirror(number, one.number, "", seen(one))
            plan.known.append(mirrors[number])
    names = {n: m.issue for n, m in mirrors.items()}
    for number, ticket in tickets.items():
        new = shown(ticket, tickets, names)
        mirror = mirrors.get(number)
        if mirror is None:
            # A raw wish is not shown before it is a ticket.
            if ticket.state is not State.IDEA and ticket.state not in FINISHED:
                extra = ("labels",) if new.labels else ()
                plan.send.append(_sending(number, None, ("title", "body", *extra), new, ""))
            continue
        issue = by_number.get(mirror.issue)
        if issue is None or seen(issue) != mirror.seen:
            plan.edited.append(number)
        elif face_hash(new) != mirror.sent and (parts := _differs(new, issue)):
            sending = _sending(number, issue.number, parts, new, _plain(issue.body))
            plan.send.append(replace(sending, seen=seen(issue), reason=_reason(ticket)))
    known = set(names.values())
    plan.unknown = [i.number for i in issues if i.open and i.number not in known]
    return plan


def _reason(ticket: Ticket) -> str | None:
    if ticket.state not in FINISHED:
        return "reopened"
    return "completed" if ticket.state is State.DONE else "not_planned"


def _plain(body: str) -> str:
    return _MARK.sub("", body)


def _differs(new: Face, issue: Issue) -> tuple[str, ...]:
    now = Face(issue.title, issue.body, issue.open, issue.labels & MANAGED_LABELS)
    # The text of a closed issue is not read, and nobody needs it to be brought up to date.
    parts = {
        "title": new.title != now.title,
        "body": issue.open and new.body != _plain(now.body),
        "state": new.open != now.open,
        "labels": issue.open and new.labels != now.labels,
    }
    return tuple(name for name, differs in parts.items() if differs)


def _sending(
    ticket: int, issue: int | None, parts: tuple[str, ...], new: Face, before: str
) -> Sending:
    lines = difflib.unified_diff(before.splitlines(), new.body.splitlines(), lineterm="", n=0)
    diff = [x for x in lines if not x.startswith(("---", "+++", "@@"))] if "body" in parts else []
    return Sending(ticket, issue, parts, new, "\n".join(diff), tuple(private_parts(new)))


def shown(ticket: Ticket, tickets: Mapping[int, Ticket], issues: Mapping[int, int]) -> Face:
    return face(
        ticket,
        [f"#{issues[b]}" if b in issues else tickets[b].title for b in sorted(ticket.blocked_by)],
    )


def seen(issue: Issue) -> str:
    """The part of an issue that the board writes, as it is on GitHub now."""
    if not issue.open:  # it is read without its text and labels
        return face_hash(Face(issue.title, "", open=False, labels=frozenset()))
    labels = issue.labels & MANAGED_LABELS
    return face_hash(Face(issue.title, _plain(issue.body), issue.open, labels))


def face_hash(what: Face) -> str:
    data = [what.title, what.body, what.open, sorted(what.labels)]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()
