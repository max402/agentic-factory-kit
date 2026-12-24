"""`afk agents`, `afk usage` and `afk heavy`: who can work, with how much room, on this machine."""

import argparse
import json
import math
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path

from afk.config.machine import load_machine, machine_file, state_folder
from afk.config.project import ConfigError, load, main_checkout
from afk.domain.lifecycle import Role
from afk.domain.staffing import Candidate, Offer, independent
from afk.engine.crew import Crew, Task
from afk.forge.app import REVIEWER, WRITER, app_problems, request
from afk.machine.slots import run_heavy
from afk.providers.tool import Outcome


def crew(args: argparse.Namespace) -> Crew:
    return Crew(load(args.project), load_machine(machine_file()), os.environ)


def show(args: argparse.Namespace) -> int:
    team = crew(args)
    offers = team.offers(team.project.agents.values())
    roles = team.project.roles
    if args.json:
        data = {
            "agents": {
                n: asdict(c)
                | {"spare": None if math.isinf(o.spare) else o.spare, "blocked": o.blocked}
                for n, c in team.project.agents.items()
                for o in [offers[n]]
            },
            "roles": {role.value: [c.name for c in pool] for role, pool in roles.items()},
        }
        print(json.dumps(data, indent=2))
        return 0
    for role, pool in roles.items():
        print(role.value.replace("_", " "))
        for c in pool:
            print(f"  {c.name:<16} level {c.level}  {_room(offers[c.name])}")
    return 0


def _room(offer: Offer) -> str:
    if offer.blocked:
        return f"waits: {offer.blocked}"
    if math.isinf(offer.spare):
        return "own server, no limit of a plan"
    return f"room {offer.spare:.1f}"


def doctor(args: argparse.Namespace) -> int:
    team = crew(args)
    problems = team.problems() + team.open_boxes(main_checkout(args.project))
    problems += _way_to_github(team)
    if args.json:
        print(json.dumps(problems, indent=2))
    else:
        print("\n".join(problems) or "every agent can start")
    return 1 if problems else 0


def _way_to_github(team: Crew) -> list[str]:
    project, machine = team.project, team.machine
    if not project.repo:
        return []
    if not (machine.writer and machine.reviewer):
        return [f"no pull requests: the two GitHub apps are missing in {machine_file()}"]
    writer = WRITER | ({"issues": "write"} if project.copy_tickets else {})
    return [
        f"the GitHub {who} {problem}"
        for who, app, needs in (
            ("writer", machine.writer, writer),
            ("reviewer", machine.reviewer, REVIEWER),
        )
        for problem in app_problems(app, project.repo, needs, request)
    ]


def try_one(args: argparse.Namespace) -> int:
    team = crew(args)
    agents = team.project.agents
    if unknown := [a for a in args.author if a not in agents]:
        raise ConfigError(f"there is no agent {unknown[0]}")
    prompt = sys.stdin.read() if args.prompt == "-" else args.prompt
    authors: tuple[Candidate, ...] = tuple(agents[a] for a in args.author)
    folder = args.folder.resolve()
    done = team.start(Task(Role(args.role), prompt, folder, args.level, authors))
    reply = done.reply
    if args.json:
        print(
            json.dumps({"agent": done.agent.name, "logs": str(done.logs)} | asdict(reply), indent=2)
        )
    else:
        used = f"{reply.input_tokens} tokens in, {reply.output_tokens} out"
        print(f"{done.agent.name}: {reply.outcome}, {used}\nLogs: {done.logs}\n")
        if authors and not independent(done.agent, authors):
            print("Note: it is not independent of the author. Nobody better is in the pool.\n")
        print(reply.text or reply.error)
    return 0 if reply.outcome is Outcome.OK else 1


def usage(args: argparse.Namespace) -> int:
    team = crew(args)
    readings = team.readings(team.project.agents.values())
    if args.json:
        print(json.dumps({name: asdict(r) for name, r in readings.items()}, indent=2))
        return 0
    for name, reading in readings.items():
        provider = team.machine.provider(name)
        if provider.url:
            slots = f"{provider.slots} at once" if provider.slots else "no limit set"
            print(f"{name}: own server, {slots}")
        elif reading.unknown:
            print(f"{name}: unknown, {reading.unknown}")
        for w in reading.windows:
            print(f"{name}: {w.name} {w.used:.0f} % used, resets {_moment(w.resets_at)}")
        if reading.pause > time.time():
            print(f"{name}: paused until {_moment(reading.pause)}, a run met the limit")
        for model, until in reading.models.items():
            if until > time.time():
                print(f"{name}: {model} paused until {_moment(until)}, a run met its limit")
    return 0


def _moment(at: float | None) -> str:
    return time.strftime("%a %d %b %H:%M", time.localtime(at)) if at else "at an unknown time"


def heavy(args: argparse.Namespace) -> int:
    machine = load_machine(machine_file())
    return run_heavy(args.command, state_folder() / "slots", machine.heavy_jobs, os.environ)


def add(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    agents = commands.add_parser("agents", help="who can work on the tickets")
    actions = agents.add_subparsers(required=True, metavar="ACTION")
    words = "the agents of each role and how much room they have"
    listing = actions.add_parser("list", help=words, description=words)
    listing.set_defaults(alone=show)
    words = "find what keeps agents from working, and what they could get at; asks no model"
    checking = commands.add_parser("doctor", help=words, description=words)
    checking.set_defaults(alone=doctor)
    words = "run one agent of a role now, outside of any ticket"
    trying = actions.add_parser("try", help=words, description=words)
    roles = sorted(set(Role) - {Role.OWNER, Role.SCRIPT})
    trying.add_argument("role", choices=[r.value for r in roles])
    trying.add_argument("prompt", help="- for stdin")
    trying.add_argument("--folder", type=Path, default=Path(), help="where it works")
    trying.add_argument("--level", type=int, default=1, help="the least level")
    trying.add_argument(
        "--author", action="append", default=[], metavar="AGENT", help="who wrote the change"
    )
    trying.set_defaults(alone=try_one)
    words = "how much of each plan is used"
    using = commands.add_parser("usage", help=words, description=words)
    using.set_defaults(alone=usage)
    for parser in (listing, checking, trying, using):
        parser.add_argument("--json", action="store_true", help="for programs")
    words = "run a build or a full test when this machine has room for it"
    big = commands.add_parser("heavy", help=words, description=words)
    big.add_argument("command", nargs="+", metavar="COMMAND", help="after --")
    big.set_defaults(alone=heavy)
