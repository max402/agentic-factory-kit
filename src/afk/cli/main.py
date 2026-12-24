"""The `afk` command. Thin: it reads arguments, calls the board or the forge and prints."""

import argparse
import json
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from importlib.metadata import version
from pathlib import Path

from afk.board.form import FormError, from_data, to_data
from afk.board.store import Board, BoardError, Link
from afk.cli import agents, dashboard, init, work
from afk.config.project import ConfigError, Places, Project, load
from afk.domain.lifecycle import FINISHED, State
from afk.domain.priority import open_blockers, order_problems, queue_key, ready_queue
from afk.domain.priority import settle_priorities as settle
from afk.domain.tickets import Kind, Lane, Priority, Size, Ticket
from afk.engine import owner
from afk.engine.crew import Nobody
from afk.forge.github import GithubError, ask_gh, read_issues
from afk.forge.issues import MOST
from afk.forge.sync import ImportReport, MirrorPlan, import_issues, plan_mirror
from afk.machine.login import LoginError
from afk.providers.tool import ToolError
from afk.workspace.git import GitError

ERRORS = (
    BoardError,
    ConfigError,
    FormError,
    GitError,
    GithubError,
    LoginError,
    Nobody,
    ToolError,
    ValueError,
    OSError,
    EOFError,
)


@dataclass(frozen=True)
class Desk:
    """What every command works with."""

    project: Project
    board: Board
    args: argparse.Namespace

    def name(self, number: int) -> str:
        return f"{self.project.key}-{number}"

    def number(self, text: str) -> int:
        """`SHOP-12` or `12` is a ticket, `#12` or `gh12` the GitHub issue."""
        for mark in ("#", "gh"):
            if text.lower().startswith(mark) and (digits := text[len(mark) :]).isdecimal():
                found = [m.ticket for m in self.board.mirrors().values() if m.issue == int(digits)]
                if not found:
                    raise BoardError(f"no ticket belongs to issue {digits}")
                return found[0]
        digits = text.upper().removeprefix(f"{self.project.key}-")
        if not digits.isdecimal():
            raise BoardError(f"{text} is no ticket; write {self.name(12)}, or gh12 for an issue")
        return int(digits)

    def say(self, data: object, text: str) -> None:
        print(json.dumps(data, ensure_ascii=False, indent=2) if self.args.json else text)


@contextmanager
def _desk(args: argparse.Namespace) -> Iterator[Desk]:
    project = load(args.project)
    places = Places.of(project.key)
    with Board.open(places.board, places.backups) as board:
        yield Desk(project, board, args)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if "alone" in args:  # does not need the board
            return int(args.alone(args))
        if "run" not in args:
            parser.print_help()
            return 0
        with _desk(args) as desk:
            return int(args.run(desk) or 0)
    except ERRORS as error:
        print(f"afk: {error}", file=sys.stderr)
        return 1


# ---------------------------------------------------------------------------------- tickets


def _ticket_new(desk: Desk) -> None:
    args = desk.args
    ticket = Ticket(0, **{"title": args.title or "", **_fields(args)})  # type: ignore[arg-type]
    number = desk.board.add(ticket, args.by, args.why)
    desk.say({"number": number}, f"{desk.name(number)} {desk.board.ticket(number).title}")


def _ticket_edit(desk: Desk) -> None:
    args, board = desk.args, desk.board
    number = desk.number(args.ticket)
    changes = _fields(args)
    if not changes and not args.state:
        raise BoardError("nothing to change")
    with board.write():
        changed = []
        if changes:
            changed = board.edit(number, changes, args.by, args.why, version=args.if_version)
        if args.state:
            owner.move(board, number, State(args.state), args.by, args.why)
            changed.append("state")
    said = f"changed {', '.join(changed)}" if changed else "nothing was different"
    desk.say({"number": number, "changed": changed}, f"{desk.name(number)}: {said}")


def _fields(args: argparse.Namespace) -> dict[str, object]:
    """From `--file` first, then from the single options."""
    data: dict[str, object] = {}
    if args.file:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        got = json.loads(text)
        if not isinstance(got, dict):
            raise FormError("the file must hold one JSON object")
        data = got
    for name in ("title", "kind", "lane", "size", "level", "priority", "order", "waiting"):
        if (value := getattr(args, name)) is not None:
            data[name] = value
    if args.story is not None:
        data["story"] = sys.stdin.read().strip() if args.story == "-" else args.story
    return from_data(data)


def _ticket_show(desk: Desk) -> None:
    number = desk.number(desk.args.ticket)
    ticket, events = desk.board.ticket(number), desk.board.events(number)
    mirror = desk.board.mirrors().get(number)
    data = to_data(ticket) | {
        "version": desk.board.version(number),
        "issue": mirror and mirror.issue,
        "events": [asdict(e) for e in events],
    }
    lines = [f"{desk.name(number)} {ticket.title}", _facts(desk, ticket)]
    if mirror:
        lines.append(f"GitHub issue {mirror.issue}")
    if ticket.waiting:
        lines.append(f"Waiting {ticket.waiting}")
    links = [("Blocked by", sorted(ticket.blocked_by))]
    links += [("Part of", [ticket.part_of] if ticket.part_of else [])]
    links += [("Found while working on", [t] if (t := ticket.discovered_from) else [])]
    lines += [f"{what} {', '.join(map(desk.name, ns))}" for what, ns in links if ns]
    proofs = [f"{c.proof.method.value} {c.proof.name}" if c.proof else "" for c in ticket.criteria]
    criteria = [
        f"{c.id} {c.text}" + (f" [{p.strip()}]" if p else "")
        for c, p in zip(ticket.criteria, proofs, strict=True)
    ]
    for title, text in [
        ("Story", ticket.story),
        ("Tasks", _list(ticket.tasks)),
        ("Criteria", _list(criteria)),
        ("Out of scope", _list(ticket.out_of_scope)),
        ("Files", _list(ticket.files)),
        ("Open questions", _list(ticket.open_questions)),
        *((d.title or "Notes", d.text) for d in ticket.details),
        ("History", _list([f"{e.at} {e.who} {e.what} {e.why}".rstrip() for e in events])),
    ]:
        if text:
            lines += ["", title, text]
    desk.say(data, "\n".join(lines))


def _facts(desk: Desk, t: Ticket) -> str:
    size = t.size.name if t.size else "no size"
    level = f"level {t.level}" if t.level else "no level"
    order = f" order {t.order}" if t.order is not None else ""
    seen = desk.board.version(t.number)
    return f"{t.kind}, {t.state}, {t.priority.name}{order}, {size}, {level}, {t.lane}, v{seen}"


def _list(points: Sequence[str]) -> str:
    return "\n".join(f"- {p}" for p in points)


def _line(desk: Desk, t: Ticket, blockers: Sequence[int] = ()) -> str:
    notes = [f"waiting {t.waiting}"] if t.waiting else []
    if blockers:
        notes.append(f"blocked by {', '.join(map(desk.name, blockers))}")
    after = f"  ({'; '.join(notes)})" if notes else ""
    return f"  {desk.name(t.number):<10} {t.priority.name}  {t.title}{after}"


def _ticket_list(desk: Desk) -> None:
    tickets = desk.board.tickets()
    states = [State(desk.args.state)] if desk.args.state else list(State)
    groups = {
        state: sorted((t for t in tickets.values() if t.state is state), key=queue_key)
        for state in states
    }
    lines = []
    for state, group in groups.items():
        if not group:
            continue
        lines.append(f"{state} ({len(group)})")
        # Finished tickets are only counted, unless somebody asks for them.
        if desk.args.state or state not in FINISHED:
            lines += [
                _line(desk, t, [] if state in FINISHED else open_blockers(t, tickets))
                for t in group
            ]
    data = [to_data(t) for group in groups.values() for t in group]
    desk.say(data, "\n".join(lines) or "no tickets")


def _ready(desk: Desk) -> None:
    tickets, notes = settle(desk.board.tickets())
    queue = [t for t in ready_queue(tickets) if not t.waiting]
    notes += [f"{desk.name(n)} {why}" for n, why in order_problems(tickets).items()]
    lines = [_line(desk, t) for t in queue] or ["nothing can start"]
    desk.say(
        {"ready": [to_data(t) for t in queue], "notes": notes},
        "\n".join(lines + [f"Note: {n}" for n in notes]),
    )


def _link(desk: Desk) -> None:
    args = desk.args
    kind = Link(args.type.replace("-", "_"))
    number, other = desk.number(args.ticket), desk.number(args.other)
    change = desk.board.unlink if args.remove else desk.board.link
    changed = change(number, kind, other, args.by, args.why)
    words = f"{desk.name(number)} {args.type.replace('-', ' ')} {desk.name(other)}"
    state = "removed" if args.remove else "linked"
    said = f"{words}: {state if changed else 'nothing to change'}"
    desk.say({"changed": changed}, said)


# ---------------------------------------------------------------------------------- GitHub


def _repo(desk: Desk) -> str:
    if not desk.project.repo:
        raise ConfigError("project.repo is not set, so there is no GitHub repository to read")
    return desk.project.repo


def _import(desk: Desk) -> None:
    issues = read_issues(_repo(desk), ask_gh)
    report = import_issues(desk.board, issues, desk.project.levels)
    desk.say(asdict(report), _import_words(desk, report))


def _import_words(desk: Desk, r: ImportReport) -> str:
    lines = [
        f"{len(r.new)} new, {len(r.updated)} updated, {len(r.kept)} left alone (changed here)",
        "The board now: " + ", ".join(f"{n} {state}" for state, n in r.states.items()),
    ]
    for title, part in [
        ("Updated", {n: ", ".join(names) for n, names in r.updated.items()}),
        ("Taken over from GitHub", r.taken),
        ("Changed on both sides, the board was kept", r.conflicts),
        ("Did not fit into a field", {n: "; ".join(notes) for n, notes in r.notes.items()}),
        ("Not ready to start", {n: _grouped(why) for n, why in r.not_ready.items()}),
    ]:
        if part:
            lines += ["", title, *(f"  {desk.name(n)}: {text}" for n, text in sorted(part.items()))]
    return "\n".join(lines)


def _grouped(problems: Sequence[str]) -> str:
    """ "AC1: no proof", "AC2: no proof" -> "AC1, AC2: no proof"."""
    where: dict[str, list[str]] = {}
    for problem in problems:
        place, _, what = problem.rpartition(": ")
        where.setdefault(what, []).append(place)
    return "; ".join(
        f"{', '.join(filter(None, at))}: {what}".removeprefix(": ") for what, at in where.items()
    )


def _sync(desk: Desk) -> int:
    if desk.args.dry_run:
        plan = plan_mirror(desk.board, read_issues(_repo(desk), ask_gh), desk.project.key)
    else:
        plan = work.copy_tickets(desk)
    desk.say(
        {
            "send": [
                {
                    "ticket": s.ticket,
                    "issue": s.issue,
                    "parts": s.parts,
                    "title": s.shown.title,
                    "body": s.shown.body,
                    "open": s.shown.open,
                    "labels": sorted(s.shown.labels),
                    "private": s.private,
                }
                for s in plan.send
            ],
            "edited": plan.edited,
            "unknown": plan.unknown,
        },
        _sync_words(desk, plan),
    )
    return 0


def _sync_words(desk: Desk, plan: MirrorPlan) -> str:
    lines = [
        f"Dry run: {len(plan.send)} to send, nothing was written"
        if desk.args.dry_run
        else f"{sum(not s.private for s in plan.send[:MOST])} sent, the next `afk sync` goes on"
    ]
    for s in plan.send:
        where = f"issue {s.issue}" if s.issue else "a new issue"
        held = f", held back because the text has {' and '.join(s.private)}" if s.private else ""
        lines += ["", f"{desk.name(s.ticket)} to {where}: {', '.join(s.parts)}{held}"]
        lines += [f"  {x}" for x in s.diff.splitlines()]
    if plan.edited:
        names = ", ".join(map(desk.name, plan.edited))
        lines += ["", f"Changed on GitHub, left alone: {names}"]
    if plan.unknown:
        lines += ["", f"Open issues without a ticket: {', '.join(map(str, plan.unknown))}"]
    return "\n".join(lines)


# ---------------------------------------------------------------------------------- arguments


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="afk", description="Continuous software development by AI agents"
    )
    parser.add_argument(
        "--version", action="version", version=f"afk {version('agentic-factory-kit')}"
    )
    parser.add_argument(
        "--project",
        type=Path,
        default=Path(),
        help="a folder in the project's checkout (default: this one)",
    )
    commands = parser.add_subparsers(metavar="COMMAND")

    ticket = commands.add_parser("ticket", help="create, show, change and list tickets")
    actions = ticket.add_subparsers(required=True, metavar="ACTION")
    new = _command(actions, "new", _ticket_new, "create a ticket")
    new.add_argument("title", nargs="?")
    _field_options(new)
    show = _command(actions, "show", _ticket_show, "everything about one ticket")
    show.add_argument("ticket")
    edit = _command(actions, "edit", _ticket_edit, "change a ticket or its state")
    edit.add_argument("ticket")
    edit.add_argument("--title")
    edit.add_argument("--state", choices=list(State))
    edit.add_argument(
        "--if-version", type=int, metavar="N", help="only if the ticket is still at this version"
    )
    _field_options(edit)
    listing = _command(actions, "list", _ticket_list, "all tickets by state")
    listing.add_argument("--state", choices=list(State))

    _command(commands, "ready", _ready, "the tickets that can start now, the first one first")
    link = _command(commands, "link", _link, "link two tickets")
    link.add_argument("ticket")
    link.add_argument("type", choices=[k.replace("_", "-") for k in Link])
    link.add_argument("other")
    link.add_argument("--remove", action="store_true")
    _signed(link)

    source = commands.add_parser("import", help="bring tickets in from elsewhere")
    sources = source.add_subparsers(required=True, metavar="SOURCE")
    _command(sources, "github", _import, "read the issues of the project; writes nothing there")
    sync = _command(commands, "sync", _sync, "copy tickets to GitHub")
    sync.add_argument("--dry-run", action="store_true", help="only show what would be sent")
    init.add(commands)
    agents.add(commands)
    dashboard.add(commands)
    work.add(_command, commands)
    return parser


def _command(
    into: "argparse._SubParsersAction[argparse.ArgumentParser]",
    name: str,
    run: Callable[[Desk], int | None],
    words: str,
) -> argparse.ArgumentParser:
    parser = into.add_parser(name, help=words, description=words)
    parser.add_argument("--json", action="store_true", help="for programs")
    parser.set_defaults(run=run)
    return parser


def _signed(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--by", default="owner", help="who does this (default: owner)")
    parser.add_argument("--why", default="", help="the reason, for the history")


def _field_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--story", metavar="TEXT", help="who wants what, and why; - for stdin")
    parser.add_argument("--kind", choices=list(Kind))
    parser.add_argument("--priority", choices=[p.name for p in Priority])
    parser.add_argument("--order", type=int, help="within one priority, smaller goes first")
    parser.add_argument("--size", choices=[s.name for s in Size])
    parser.add_argument("--level", type=int, choices=[1, 2, 3], help="what an agent must handle")
    parser.add_argument("--lane", choices=list(Lane))
    parser.add_argument("--waiting", metavar="WHY", help='what it waits for, "" for nothing')
    parser.add_argument(
        "--file", metavar="JSON", help="fields as `afk ticket show --json` prints them; - for stdin"
    )
    _signed(parser)


if __name__ == "__main__":
    sys.exit(main())
