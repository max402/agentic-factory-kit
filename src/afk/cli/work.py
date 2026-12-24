"""`afk run` and what steers it, and the commands of the daily session."""

import argparse
import os
import shlex
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from importlib.resources import files
from pathlib import Path
from typing import Any, Protocol

from afk.board.store import Board
from afk.config.machine import load_machine, machine_file, state_folder
from afk.config.project import ConfigError, Places, Project, main_checkout
from afk.domain.lifecycle import FINISHED, State
from afk.domain.tickets import Ticket
from afk.domain.undo import Act, Place, why_not
from afk.engine import owner
from afk.engine.checks import has_room, run_checks
from afk.engine.cost import cost_of, cost_words
from afk.engine.crew import Crew
from afk.engine.health import SIGN, all_lessons, judge
from afk.engine.loop import Loop
from afk.engine.report import MARK, OWNER, collect, decision_line, news_of_decisions, words
from afk.engine.service import Switches, serve
from afk.engine.update import Updates
from afk.engine.watch import forecast, forecast_words
from afk.engine.wiki import pages, problems
from afk.forge.app import SignedIn, ci_passed
from afk.forge.github import ask_gh, read_issues, repo_of
from afk.forge.issues import Copies, asks_as, copy_now
from afk.forge.pulls import Pulls
from afk.forge.sync import MirrorPlan, catch_up, import_issues
from afk.machine.login import AtLogin
from afk.providers.catalog import STEERING, tool_of
from afk.providers.tool import talk
from afk.workspace.code import OwnCode
from afk.workspace.git import Workspace, tracked

OWN_KEY = "AFK"  # the project in which afk works on itself
LEAST_ROOM = 10 * 1024**3  # bytes on the disk for one more checkout


class Desk(Protocol):
    @property
    def project(self) -> Project: ...
    @property
    def board(self) -> Board: ...
    @property
    def args(self) -> argparse.Namespace: ...
    def name(self, number: int) -> str: ...
    def number(self, text: str) -> int: ...
    def say(self, data: object, text: str) -> None: ...


def loop_of(desk: Desk) -> Loop:
    project, machine = desk.project, load_machine(machine_file())
    main, folder = main_checkout(desk.args.project), Places.of(project.key).work
    work, pulls = Workspace(main, folder, project.base), None
    if project.repo and machine.writer and machine.reviewer:
        writer = SignedIn(machine.writer, project.repo)
        pulls = Pulls(project.repo, project.base, writer, SignedIn(machine.reviewer, project.repo))
        work = replace(work, login=writer.git_login)
    return Loop(
        desk.board,
        Crew(project, machine, os.environ),
        work,
        _state(desk) / "runs",
        partial(run_checks, machine, os.environ),
        # Without a repository on GitHub nothing gets public. With one, `run` looks.
        Place(bool(project.repo), project.public_ok, project.deploys),
        forge=pulls,
        guarded=STEERING,
        say=lambda text: print(time.strftime("%H:%M:%S"), text, flush=True),
        has_room=lambda: has_room(folder, LEAST_ROOM),
        improve=partial(_improve, project.key),
    )


def _improve(key: str, title: str, story: str) -> str:
    """Puts a fault of afk on afk's own board, if the owner has one, as an idea."""
    own = Places.of(OWN_KEY)
    if not own.board.exists():
        return ""
    with Board.open(own.board, own.backups) as board:
        old = [n for n, t in board.tickets().items() if t.title == title]
        number = old[0] if old else board.add(Ticket(0, title, story=story), f"afk in {key}")
    return f"{OWN_KEY}-{number}"


def _health(desk: Desk) -> None:
    if desk.args.now:
        found, _ = loop_of(desk).health.new_signs()
        text = "\n".join(f"{s.text} ({', '.join(map(desk.name, s.tickets))})" for s in found)
        desk.say([asdict(s) for s in found], text or "no new signs of trouble")
        return
    judged = desk.board.noted(SIGN)[-20:]
    lines = [f"{e.at[:16]}  {e.detail['sign']}: {e.detail['verdict']}. {e.why}" for e in judged]
    desk.say([asdict(e) for e in judged], "\n".join(lines) or "nothing was judged yet")


def _wiki(desk: Desk) -> None:
    if not desk.project.wiki:
        raise ConfigError('there is no wiki; name its folder with wiki = "docs/wiki" in [project]')
    root = main_checkout(desk.args.project)
    folder = root / desk.project.wiki
    wrong = [(str(p.path.relative_to(folder)), text) for p, text in problems(folder, tracked(root))]
    text = "\n".join(f"{name} {text}" for name, text in wrong)
    good = f"{len(pages(folder))} pages, nothing wrong"
    desk.say([{"page": name, "problem": text} for name, text in wrong], text or good)


def _lessons(desk: Desk) -> None:
    for number, keep in ((desk.args.keep, True), (desk.args.drop, False)):
        if number is not None:
            text = judge(desk.board, number, OWNER, keep=keep)
            desk.say({"number": number, "keep": keep}, f"{'kept' if keep else 'dropped'}: {text}")
            return
    found = all_lessons(desk.board)
    words = {None: "proposed", True: "kept", False: "refused"}
    lines = [f"{x.number:>3} {words[x.kept]:<9} {x.text}" for x in found]
    desk.say([asdict(x) for x in found], "\n".join(lines) or "none yet")


def _state(desk: Desk) -> Path:
    return state_folder() / "loops" / desk.project.key.lower()


def _run(desk: Desk) -> int:
    loop = loop_of(desk)
    if desk.args.only_proofs:
        loop.forge, loop.only_proofs = None, True  # it pushes nothing, so it needs no way out
    elif isinstance(loop.forge, Pulls):
        if repo_of(loop.work.main) != desk.project.repo:
            raise ConfigError(f"the origin of this checkout is not {desk.project.repo}")
        loop.place = replace(loop.place, public=loop.forge.is_public())
        if why := why_not(Act.PUSH_BRANCH, loop.place):
            raise ConfigError(f"{why}. If afk may work there, set policy.public_ok to true")
        writer, project = loop.forge.writer, desk.project
        issues = read_issues(project.repo, asks_as(writer))
        for number, what in catch_up(desk.board, issues).items():
            loop.say(f"{desk.name(number)}: {what}")
        loop.aside = Copies(
            desk.board, writer, project.repo, project.key, loop.say, copy=project.copy_tickets
        )
    elif not loop.work.is_practice():
        raise ConfigError(
            "afk has no way to GitHub: set project.repo, and the two apps under [github]"
            f" in {machine_file()}"
        )
    until_done = desk.args.until_done or desk.args.only_proofs
    updates = _updates(loop.say)
    if serve(loop, Switches(_state(desk)), until_done=until_done, updates=updates):
        return 0
    raise ConfigError("the loop of this project runs already")


def _updates(say: Callable[[str], None]) -> Updates | None:
    machine = load_machine(machine_file())
    if not machine.update_itself:
        return None
    code = Path(__file__).resolve().parents[3]
    repo = repo_of(code) if (code / ".git").exists() else ""
    if not repo:
        raise ConfigError("update_itself needs afk to run from a checkout of its repository")
    tested = partial(ci_passed, machine.writer, repo)
    return Updates(OwnCode(code), tested, state_folder() / "own", say)


def copy_tickets(desk: Desk) -> MirrorPlan:
    """Once, for `afk sync`. The loop does it by itself."""
    forge, project = loop_of(desk).forge, desk.project
    if not project.copy_tickets:
        raise ConfigError("copying is off; set policy.copy_tickets to true, or use --dry-run")
    if not isinstance(forge, Pulls):
        raise ConfigError(f"set project.repo, and the two apps under [github] in {machine_file()}")
    place = Place(forge.is_public(), project.public_ok, project.deploys)
    if why := why_not(Act.COMMENT, place):
        raise ConfigError(f"{why}. If afk may write there, set policy.public_ok to true")
    return copy_now(desk.board, forge.writer, project.repo, project.key)


def _status(desk: Desk) -> None:
    loop, switches = loop_of(desk), Switches(_state(desk))
    pid, paused = switches.running(), switches.paused.exists()
    head = f"runs as process {pid}" if pid else "does not run; start it with `afk run`"
    lines = [f"The loop {head}{', paused' if paused else ''}"]
    tickets = desk.board.tickets()
    waits = {
        n: loop.why(n)
        for n, t in tickets.items()
        if t.state not in FINISHED | {State.PARKED, State.IDEA, State.SHAPING}
    }
    lines += [f"  {desk.name(n)}  {tickets[n].state}: {why}" for n, why in waits.items()]
    desk.say({"process": pid, "paused": paused, "tickets": waits}, "\n".join(lines))


def _watch(desk: Desk) -> None:
    if desk.project.repo and not desk.args.no_import:
        import_issues(desk.board, read_issues(desk.project.repo, ask_gh), desk.project.levels)
    loop, crew = loop_of(desk), Crew(desk.project, load_machine(machine_file()), os.environ)
    found, tickets = forecast(loop, crew), desk.board.tickets()
    text = forecast_words(found, desk.name, lambda n: tickets[n].title)
    desk.say(asdict(found), text or "nothing to do")


def _why(desk: Desk) -> None:
    number = desk.number(desk.args.ticket)
    why = loop_of(desk).why(number)
    desk.say({"number": number, "why": why}, why)


def _pause(desk: Desk) -> None:
    Switches(_state(desk)).pause()
    desk.say({"paused": True}, "paused: what runs is finished, nothing new starts")


def _resume(desk: Desk) -> None:
    Switches(_state(desk)).resume()
    desk.say({"paused": False}, "goes on")


def _restart(desk: Desk) -> None:
    """This process runs the new code already, so code that does not even start gets no further."""
    loop_of(desk)
    switches = Switches(_state(desk))
    before = switches.restart()
    if before is None:
        raise ConfigError("the loop does not run; start it with `afk run`")
    for _ in range(90):
        time.sleep(1)
        if switches.started() != before and switches.running():
            said = "restarted with the code as it is now; running agents go on"
            desk.say({"restarted": True}, said)
            return
    raise ConfigError(f"the loop has not come back; see {_state(desk)}")


def _stop(desk: Desk) -> None:
    stopped = Switches(_state(desk)).stop()
    said = "stops; the next `afk run` repeats what was running" if stopped else "it does not run"
    desk.say({"stopped": stopped}, said)


def at_login(desk: Desk) -> AtLogin:
    checkout = main_checkout(desk.args.project).resolve()
    return AtLogin(desk.project.key, checkout, _state(desk) / "loop.log", os.environ)


def _login(desk: Desk) -> None:
    start = at_login(desk)
    if desk.args.what == "show":
        desk.say({"file": str(start.file), "text": start.text()}, start.text().rstrip())
    elif desk.args.what == "on":
        start.turn_on()
        said = f"on: the loop runs now and after each login. It writes to {start.log}"
        desk.say({"on": True, "file": str(start.file)}, said)
    elif desk.args.what == "off":
        was = start.turn_off()
        said = "off, and the loop that it had started has ended" if was else "it was off already"
        desk.say({"on": False}, said)
    else:
        on = start.is_on()
        desk.say({"on": on}, "on" if on else "off; `afk login on` starts the loop at each login")


def _report(desk: Desk) -> None:
    board = desk.board
    if desk.args.told is not None:
        with board.write():
            board.set_mark(MARK, desk.args.told)
            board.put_talk(desk.args.told, desk.args.minutes, desk.args.state)
        desk.say({"told": desk.args.told}, "the next report starts after this one")
        return
    found = collect(board, 0 if desk.args.since == "start" else board.mark(MARK))
    end = f"\n\nWhen all of it is told: afk report --told {found.until}"
    desk.say(asdict(found), words(found, desk.name) + end)


def _cost(desk: Desk) -> None:
    since = ""
    if desk.args.days is not None:
        since = (datetime.now(UTC) - timedelta(days=desk.args.days)).isoformat(timespec="seconds")
    cost = cost_of(desk.board, since)
    desk.say(asdict(cost), cost_words(cost, desk.name))


def _decisions(desk: Desk) -> None:
    text = " ".join(desk.args.text).lower()
    found = [
        d for d in desk.board.decisions() if text in f"{d.question} {d.chosen} {d.why}".lower()
    ]
    if desk.args.new:
        since = {d.number for d in news_of_decisions(desk.board, desk.board.mark(MARK))}
        found = [d for d in found if d.number in since]
    lines = [f"{d.state:<9}{decision_line(d, desk.name)}" for d in found]
    desk.say([asdict(d) for d in found], "\n".join(lines) or "none")


def _approve(desk: Desk) -> None:
    said = owner.approve(desk.board, desk.args.number, desk.args.words)
    desk.say({"number": desk.args.number, "said": said}, said)


def _change(desk: Desk) -> None:
    said = owner.change(desk.board, desk.args.number, desk.args.to, desk.args.words)
    desk.say({"number": desk.args.number, "said": said}, said)


def _session(desk: Desk) -> None:
    prompt = _prompt(desk, "first.md" if desk.args.first else "session.md")
    if desk.args.task:
        prompt = _prompt(desk, "task.md")
    desk.say({"prompt": prompt}, prompt)


def _prompt(desk: Desk, name: str) -> str:
    text = (files("afk.cli") / name).read_text(encoding="utf-8")
    program = shlex.join([sys.executable, "-P", "-m", "afk.cli.main"])
    text = text.replace("{program}", shutil.which("afk") or program)
    return text.replace("{project}", str(main_checkout(desk.args.project).resolve()))


def _skills(args: argparse.Namespace) -> int:
    """Each one only leads to a command, so an old copy never says something old."""
    for source in sorted((files("afk.cli") / "skills").iterdir(), key=lambda f: f.name):
        name, text = source.name.removesuffix(".md"), source.read_text(encoding="utf-8")
        target = args.folder.expanduser() / name / "SKILL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        print(target)
    return 0


def _coordinator(desk: Desk) -> None:
    """Becomes the coding tool, so that the owner can talk to it."""
    provider = load_machine(machine_file()).provider(desk.args.tool)
    first = desk.args.first or not (desk.board.brief() or desk.board.tickets())
    prompt = _prompt(desk, "first.md" if first else "session.md")
    command = talk(tool_of(provider), prompt, os.environ)
    os.chdir(main_checkout(desk.args.project))
    os.execv(command[0], command)  # noqa: S606


def _brief(desk: Desk) -> None:
    if desk.args.file:
        source = desk.args.file
        text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
        desk.board.put_brief(text, desk.args.by)
        desk.say({"saved": True}, "saved; the analyst and the architect get it from now on")
        return
    text = desk.board.brief()
    desk.say({"brief": text}, text or "there is none; `afk session --first` leads to one")


def add(command: Callable[..., argparse.ArgumentParser], into: Any) -> None:  # noqa: ANN401
    run = command(into, "run", _run, "work on the tickets until `afk stop`")
    run.add_argument("--until-done", action="store_true", help="end when nothing is left to do")
    run.add_argument(
        "--only-proofs",
        action="store_true",
        help="only add the missing proofs to tickets that are ready otherwise, then end",
    )
    command(into, "status", _status, "what runs, and why each open ticket is where it is")
    watch = command(into, "watch", _watch, "what afk would do now; starts and changes nothing")
    watch.add_argument("--no-import", action="store_true", help="do not read GitHub before")
    why = command(into, "why", _why, "why a ticket is where it is")
    why.add_argument("ticket")
    command(into, "pause", _pause, "finish what runs and start nothing new")
    command(into, "resume", _resume, "end the pause")
    command(into, "restart", _restart, "take in new code of afk; the running agents go on")
    command(into, "stop", _stop, "end the loop and the agents it runs")

    login = command(into, "login", _login, "start the loop by itself at each login on this Mac")
    login.add_argument("what", nargs="?", choices=["on", "off", "show"], help="show: the file")

    report = command(into, "report", _report, "the news since the last session")
    report.add_argument("--since", choices=["last", "start"], default="last")
    report.add_argument("--told", type=int, metavar="N", help="the owner knows all up to here")
    report.add_argument("--minutes", type=float, help="with --told: how long the talk took")
    report.add_argument(
        "--state", default="", help="with --told: how the product is doing, in a plain sentence"
    )
    cost = command(into, "cost", _cost, "the tokens used, by kind of work, agent and ticket")
    cost.add_argument("--days", type=float, help="only the last days (default: everything)")
    decisions = command(into, "decisions", _decisions, "all decisions, or those with a text")
    decisions.add_argument("text", nargs="*")
    decisions.add_argument("--new", action="store_true", help="only those since the last session")
    approve = command(into, "approve", _approve, "allow one step that cannot be undone")
    approve.add_argument("number", type=int)
    change = command(into, "change", _change, "decide something else than afk did, or say no")
    change.add_argument("number", type=int)
    change.add_argument("to", help="what the owner wants instead")
    for parser in (approve, change):
        parser.add_argument("--words", default="", help="what the owner said")
    session = command(into, "session", _session, "the prompt for the daily session")
    kinds = session.add_mutually_exclusive_group()
    kinds.add_argument("--first", action="store_true", help="for the first talk about a product")
    kinds.add_argument(
        "--task", action="store_true", help="the short text for a scheduled task that starts it"
    )
    talk_to = command(into, "coordinator", _coordinator, "open a coding tool and talk to it")
    talk_to.add_argument("tool", help="its name, or that of a provider in machine.toml")
    talk_to.add_argument("--first", action="store_true", help="talk about the product first")
    health = command(into, "health", _health, "signs of trouble, and what came of them")
    health.add_argument("--now", action="store_true", help="look now, without asking a model")
    command(into, "wiki", _wiki, "what is wrong or out of date in the project's wiki")
    lessons = command(into, "lessons", _lessons, "what agents have learned about this project")
    lessons.add_argument("--keep", type=int, metavar="N", help="tell it to the next agents")
    lessons.add_argument("--drop", type=int, metavar="N", help="do not tell it any more")
    skills = into.add_parser("skills", help="write afk's skills for coding tools into a folder")
    skills.add_argument("folder", type=Path, help="such as .agents/skills in the project")
    skills.set_defaults(alone=_skills)
    brief = command(into, "brief", _brief, "what the product is for, as the owner said it")
    brief.add_argument("--file", metavar="FILE", help="save this text; - for stdin")
    brief.add_argument("--by", default="owner", help="who does this (default: owner)")
