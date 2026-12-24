"""`afk init`: guides through the options, shows the result and writes it after a yes."""

import argparse
import os
import shutil
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from difflib import unified_diff
from pathlib import Path

from afk.config.machine import Machine, Provider, load_machine, machine_file, parse_machine
from afk.config.project import (
    FILE,
    JUDGES_FROM,
    MAX_LEVEL,
    ConfigError,
    Project,
    load,
    main_checkout,
    parse,
    too_weak,
)
from afk.config.write import project_text, provider_text
from afk.domain.lanes import AUTO_MERGE
from afk.domain.lifecycle import Role
from afk.domain.staffing import Candidate
from afk.engine.crew import COMMANDS, Crew
from afk.forge.github import repo_of
from afk.providers.catalog import FOR_SERVERS, HOSTED, SERVED_LEVEL, TOOLS, WANTED, tool_of
from afk.providers.tool import ToolError, environment, program, served

ROLES = {
    Role.ARCHITECT: "keeps the design and reviews changes to it; level 3 or more; reads only",
    Role.ANALYST: "turns wishes into tickets and orders them; reads only",
    Role.DEV: "builds and repairs normal tickets",
    Role.SENIOR_DEV: "difficult tickets, and the one rescue when a dev gets stuck",
    Role.REVIEWER: "checks changes; level 3 or more, and stronger than who wrote them; reads only",
    Role.QA: "tries the running product and reports defects; reads only",
}
COMMENT = "# Made by `afk init`. Run it again to change it, or edit it by hand.\n\n"


@dataclass(frozen=True)
class Option:
    provider: str
    model: str
    level: int
    draws_on: str
    efforts: tuple[str, ...] = ()  # empty: unknown

    def effort(self, wished: str) -> str:
        if not self.efforts or wished in self.efforts:
            return wished
        return "medium" if "medium" in self.efforts else self.efforts[-1]


@dataclass
class Guide:
    project: Project
    machine: Machine
    env: Mapping[str, str]
    ask: Callable[[str], str]
    say: Callable[[str], None]
    new_servers: list[Provider] = field(default_factory=list)

    def question(self, words: str, default: str = "") -> str:
        return self.ask(f"{words}{f' [{default}]' if default else ''}: ").strip() or default

    def yes(self, words: str, *, default: bool) -> bool:
        while True:
            got = self.question(f"{words} (y/n)", "y" if default else "n").lower()
            if got[:1] in {"y", "n"}:
                return got[0] == "y"

    # ---------------------------------------------------------------------- questions

    def answers(self) -> Project:
        key = self.question("Short key in front of ticket numbers", self.project.key).upper()
        repo = self.question("Repository on GitHub, - for none", self.project.repo or "-")
        self._servers()
        options = self._options()
        self.say("\nWho can work here:")
        for n, o in enumerate(options, 1):
            self.say(f"  {n:>2}  {o.model}, level {o.level}, uses {o.draws_on}")
        self.say(
            "A ticket needs level 1 to 3. A reviewer needs a higher level than the author.\n"
            "Of several agents, the one with the most of its plan left works first."
        )
        agents: dict[str, Candidate] = {}
        roles = {role: self._pool(role, options, agents) for role in ROLES}
        merge = self.yes(
            "May afk merge approved changes without you",
            default=bool(self.project.auto_merge),
        )
        lanes = self.project.auto_merge or AUTO_MERGE
        architect = self.yes(
            "Should the architect also review standard tickets",
            default=self.project.architect_on_standard,
        )
        made = replace(
            self.project,
            key=key,
            repo="" if repo == "-" else repo,
            auto_merge=lanes if merge else frozenset(),
            architect_on_standard=architect,
            agents=agents,
            roles=roles,
        )
        return parse(tomllib.loads(project_text(made)))  # the same checks as for a file

    def _servers(self) -> None:
        self.say("\nModel servers of your own, besides the coding tools with a plan:")
        for p in self.machine.providers.values():
            if p.url:
                self.say(f"  {p.name}: {p.url}")
        while url := self.question("Address of another one, like http://127.0.0.1:8000"):
            name = self.question("  A short name for it")
            key_file = self.question("  File with its key, if it needs one")
            slots = self.question("  How many agents at once, 0 for no limit", "1")
            table = {"tool": FOR_SERVERS, "url": url.rstrip("/"), "key_file": key_file}
            if name in self.machine.providers:
                self.say(f"  Not added: there is a {name} already")
                continue
            try:
                slot_count = int(slots)
                server = parse_machine(
                    {"providers": {name: table | {"slots": slot_count}}}
                ).providers[name]
                self.say(f"  It serves {', '.join(served(server))}")
            except (ConfigError, ToolError, ValueError) as error:
                self.say(f"  Not added: {error}")
                continue
            self.new_servers.append(server)
            self.machine = replace(self.machine, providers={**self.machine.providers, name: server})

    def _options(self) -> list[Option]:
        """What this machine can use. It asks the tools and servers, never a model."""
        found: list[Option] = []
        for p in self.machine.providers.values():
            if p.url:
                try:
                    models = served(p)
                except (ToolError, ConfigError) as error:
                    self.say(f"  {p.name}: {error}")
                    continue
                # A server lists one model under several names. The one with a path is its file.
                names = [m for m in models if "/" not in m] or list(models)
                found += [
                    Option(p.name, m, SERVED_LEVEL, f"your server {p.name}", models[m].efforts)
                    for m in names
                ]
        for name, usual in HOSTED.items():
            provider, tool = self.machine.provider(name), TOOLS[name]
            try:
                program(tool, environment(tool, provider, self.env))
            except (ToolError, ConfigError) as error:
                self.say(f"  {name}: {error}")
                continue
            found += [
                Option(name, m.name, m.level, f"your {name} plan", tool.efforts) for m in usual
            ]
        known = {(o.provider, o.model) for o in found}
        # What is configured stays an option, even if its server is away at the moment.
        for c in self.project.agents.values():
            if (c.provider, c.model) not in known:
                found.append(Option(c.provider, c.model, c.level, "configured now"))
                known.add((c.provider, c.model))
        if not found:
            raise ConfigError("no coding tool and no model server was found")
        return found

    def _pool(
        self, role: Role, options: list[Option], agents: dict[str, Candidate]
    ) -> tuple[Candidate, ...]:
        self.say(f"\n{role.value.replace('_', ' ')}: {ROLES[role]}")
        before = self._before(role, options)
        default = " ".join(str(options.index(o) + 1) for o, _, _ in before) or "-"
        while True:
            got = self.question(
                "Who may do it? Numbers, the preferred first, - for nobody", default
            )
            numbers = [] if got == "-" else got.replace(",", " ").split()
            if not all(n.isdecimal() and 1 <= int(n) <= len(options) for n in numbers):
                continue
            chosen = list(dict.fromkeys(options[int(n) - 1] for n in numbers))
            readers = [o.model for o in chosen if role in COMMANDS and not self._can_write(o)]
            if not readers:
                break
            self.say(f"  {', '.join(readers)} may only read, so it cannot be a {role.value}")
        pool, known = [], dict(agents)
        for option in chosen:
            effort, level = next(
                ((e, lv) for o, e, lv in before if o == option), ("medium", option.level)
            )
            words = f" ({', '.join(option.efforts)})" if option.efforts else ""
            while True:
                effort = self.question(f"  Effort of {option.model}{words}", effort)
                if not option.efforts or effort in option.efforts:
                    break
            answer = self.question(f"  Its level, 1 to {MAX_LEVEL}", str(level))
            pool.append(_agent(agents, option, effort, int(answer) if answer.isdecimal() else 0))
        if weak := too_weak(role, pool):
            self.say(f"  {', '.join(weak)} is too weak to judge a change; level {JUDGES_FROM} is")
            self.say("  the least. When no strong one can start, the review waits.")
            agents.clear()
            agents.update(known)
            return self._pool(role, options, agents)
        return tuple(pool)

    def _can_write(self, option: Option) -> bool:
        return tool_of(self.machine.provider(option.provider)).can_write

    def _before(self, role: Role, options: list[Option]) -> list[tuple[Option, str, int]]:
        """What to suggest: the pool as configured, else the usual one."""
        if self.project.roles:
            by_name = {(o.provider, o.model): o for o in options}
            pool = self.project.roles.get(role, ())
            return [(by_name[c.provider, c.model], c.effort, c.level) for c in pool]
        own = [o for o in options if o.provider not in HOSTED]
        if role in {Role.DEV, Role.QA} and own:
            return [(o, o.effort("high"), o.level) for o in _one_each(own)][
                : None if role is Role.DEV else 1
            ]
        for name, models in HOSTED.items():
            hosted = {o.model: o for o in options if o.provider == name}
            if all(m.name in hosted for m in models):
                wanted = WANTED[role] or [(1, "medium")]
                return [(hosted[models[n].name], e, models[n].level) for n, e in wanted]
        return []


def _one_each(options: Iterable[Option]) -> list[Option]:
    """The first model of each server; others are often the same one under another name."""
    return list({o.provider: o for o in reversed(list(options))}.values())[::-1]


def _agent(agents: dict[str, Candidate], option: Option, effort: str, level: int) -> Candidate:
    """The same agent for the same settings, so that a role can share it."""
    made = Candidate("", option.model, level, effort, option.provider)
    for known in agents.values():
        if replace(known, name="") == made:
            return known
    short = "".join(c if c.isalnum() else "-" for c in option.model.lower()).strip("-")
    name = base = f"{short}-{effort}" if effort else short
    n = 2
    while name in agents:
        name, n = f"{base}-{n}", n + 1
    agents[name] = replace(made, name=name)
    return agents[name]


# ------------------------------------------------------------------------------- the command


def init(args: argparse.Namespace) -> int:
    root = main_checkout(args.project)
    path, machine_path = root / FILE, machine_file()
    machine = load_machine(machine_path)
    before = path.read_text(encoding="utf-8") if path.exists() else ""
    servers: list[Provider] = []
    if args.source:
        text = args.source.read_text(encoding="utf-8")
        project = parse(tomllib.loads(text))
    else:
        start = load(root) if before else Project(_key(root), repo_of(root))
        guide = Guide(start, machine, os.environ, input, print)
        project = guide.answers()
        text, servers, machine = COMMENT + project_text(project), guide.new_servers, guide.machine
    print(f"\n{path}")
    lines = unified_diff(before.splitlines(), text.splitlines(), lineterm="", n=1)
    print("\n".join(list(lines)[2:]) or "nothing changes")
    more = "\n".join(provider_text(s) for s in servers)
    if more:
        print(f"\n{machine_path}, added:\n{more}")
    for problem in Crew(project, machine, os.environ).problems():
        print(f"Note: {problem}")
    if not args.source and input("\nWrite this? (y/n) [n]: ").strip().lower()[:1] != "y":
        print("nothing was written")
        return 1
    _write(path, text)
    if more:
        old = machine_path.read_text(encoding="utf-8") if machine_path.exists() else ""
        _write(machine_path, f"{old.rstrip()}\n\n{more}".lstrip())
    _hide(root)
    print("written")
    return 0


def _key(root: Path) -> str:
    letters = "".join(c for c in root.name.upper() if c.isascii() and c.isalnum())
    return letters.lstrip("0123456789")[:4]


def _write(path: Path, text: str) -> None:
    """Keeps the version before as `….before`, comments included."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") != text:
        shutil.copy2(path, path.with_name(path.name + ".before"))
    new = path.with_name(path.name + ".new")
    new.write_text(text, encoding="utf-8")
    new.replace(path)


def _hide(root: Path) -> None:
    """Keeps `.afk` out of `git status` without changing the project."""
    exclude = root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if "/.afk/" not in text.splitlines():
        exclude.write_text(f"{text.rstrip()}\n/.afk/\n".lstrip(), encoding="utf-8")


def add(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    words = "set afk up for a project, or change its team"
    parser = commands.add_parser("init", help=words, description=words)
    parser.add_argument(
        "--from",
        dest="source",
        type=Path,
        metavar="FILE",
        help="take this configuration and ask nothing",
    )
    parser.set_defaults(alone=init)
