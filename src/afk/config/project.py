"""The project's configuration, `.afk/config.toml` in its main checkout.

A setting nobody knows is an error, so that a typing mistake never passes unnoticed.
"""

import os
import re
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from afk.domain.lanes import AUTO_MERGE
from afk.domain.lifecycle import Role
from afk.domain.staffing import Candidate
from afk.domain.tickets import Lane

FILE = Path(".afk") / "config.toml"
KNOWN: dict[str, set[str] | None] = {
    "project": {"key", "repo", "base", "wiki"},
    "policy": {
        "auto_merge",
        "architect_on_standard",
        "public_ok",
        "deploys",
        "copy_tickets",
        "health_hours",
    },
    "paths": {"sensitive", "cannot_undo"},
    "checks": {"commands", "minutes"},
    "import": {"levels"},
    "roles": {"analyst", "architect", "dev", "senior_dev", "reviewer", "qa"},
    "qa": None,  # the owner names the profiles
    "agents": None,  # the owner names them
}
MAX_LEVEL = 5  # tickets need 1 to 3; more is for reviewers of the strongest authors
# Weaker agents may write, but not judge. When none of the strong ones can start, a review waits.
JUDGES, JUDGES_FROM = (Role.REVIEWER, Role.ARCHITECT), 3
LONGEST_NOTE = 4000  # characters, because every run of the role reads them
_KEY = re.compile(r"[A-Z][A-Z0-9]{1,9}")
_REPO = re.compile(r"[\w.-]+/[\w.-]+")
_NAME = re.compile(r"\w[\w.:/\[\]-]*")  # never starts with a dash: it becomes an argument


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class QaProfile:
    """One way to try the product. With both, the agent gets to see what the command printed."""

    name: str
    command: str = ""  # its output must say how many tests ran
    task: str = ""  # what an agent with the role qa does to try it
    minutes: float = 15


@dataclass(frozen=True)
class Project:
    key: str  # in front of every ticket number
    repo: str = ""  # owner/name on GitHub; empty: a project without GitHub
    auto_merge: frozenset[Lane] = AUTO_MERGE
    architect_on_standard: bool = True
    base: str = "main"  # the branch that changes are merged into
    public_ok: bool = False  # the owner allows work although the repository is public
    deploys: bool = False  # a merge into the base branch deploys by itself
    copy_tickets: bool = False  # to GitHub issues, one way
    sensitive: tuple[str, ...] = ()  # path patterns that make a ticket a careful one
    cannot_undo: tuple[str, ...] = ()  # and those whose merge waits for the owner
    checks: tuple[str, ...] = ()  # shell commands that must pass on every commit
    check_minutes: float = 30
    qa: Mapping[str, QaProfile] = field(default_factory=dict)
    # GitHub label -> the level an agent needs. Only the import uses it.
    levels: Mapping[str, int] = field(default_factory=dict)
    agents: Mapping[str, Candidate] = field(default_factory=dict)
    # Who may work in a role, in the owner's order of preference.
    roles: Mapping[Role, tuple[Candidate, ...]] = field(default_factory=dict)
    # What the owner tells everybody in a role, from `.afk/roles/ROLE.md`.
    notes: Mapping[Role, str] = field(default_factory=dict)
    health_hours: float = 3  # between two looks for signs of trouble; 0: never
    wiki: str = ""  # a folder in the repository with pages of background knowledge


@dataclass(frozen=True)
class Places:
    """Where afk keeps what belongs to a project but not into its checkout."""

    board: Path
    backups: Path
    work: Path  # the agents' checkouts; everything else here is closed to them

    @staticmethod
    def of(key: str, env: Mapping[str, str] = os.environ) -> "Places":
        home = Path(env.get("HOME") or Path.home())
        data = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
        state = Path(env.get("XDG_STATE_HOME") or home / ".local" / "state")
        name = key.lower()
        board = data / "afk" / name / "board.db"
        return Places(board, state / "afk" / "backups" / name, home / ".afk" / "work" / name)


def main_checkout(start: Path) -> Path:
    """The main checkout for a folder in it or in one of its worktrees."""
    for folder in (start.resolve(), *start.resolve().parents):
        git = folder / ".git"
        if git.is_dir():
            return folder
        if git.is_file():  # a worktree: the file names its folder inside the main .git
            inside = folder / git.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
            common = inside / "commondir"
            if common.is_file():
                return (inside / common.read_text(encoding="utf-8").strip()).resolve().parent
            return folder
    raise ConfigError(f"{start} is not inside a git checkout")


def load(start: Path) -> Project:
    path = main_checkout(start) / FILE
    try:
        with path.open("rb") as file:
            return replace(parse(tomllib.load(file)), notes=_notes(path.parent / "roles"))
    except FileNotFoundError:
        raise ConfigError(f"{path} is missing") from None
    except (tomllib.TOMLDecodeError, ConfigError) as error:
        raise ConfigError(f"{path}: {error}") from None


def _notes(folder: Path) -> dict[Role, str]:
    out = {}
    for file in sorted(folder.glob("*.md")):
        if file.stem not in set(Role):
            raise ConfigError(f"roles/{file.name}: there is no such role; {', '.join(Role)}")
        text = file.read_text(encoding="utf-8").strip()
        if len(text) > LONGEST_NOTE:
            raise ConfigError(f"roles/{file.name} has more than {LONGEST_NOTE} characters")
        if text:
            out[Role(file.stem)] = text
    return out


def parse(doc: Mapping[str, object]) -> Project:
    tables = {name: _table(doc, name) for name in KNOWN}
    unknown = [name for name in doc if name not in KNOWN] + [
        f"{name}.{key}"
        for name, table in tables.items()
        for key in table
        if key not in (KNOWN[name] or table)
    ]
    if unknown:
        raise ConfigError(f"unknown settings: {', '.join(unknown)}")
    project, policy = tables["project"], tables["policy"]
    key, repo = project.get("key"), project.get("repo", "")
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ConfigError('project.key must be 2 to 10 capital letters or digits, like "SHOP"')
    if not isinstance(repo, str) or (repo and not _REPO.fullmatch(repo)):
        raise ConfigError('project.repo must look like "owner/name"')
    architect = policy.get("architect_on_standard", True)
    if not isinstance(architect, bool):
        raise ConfigError("policy.architect_on_standard must be true or false")
    base, minutes = project.get("base", "main"), tables["checks"].get("minutes", 30)
    if not isinstance(base, str) or not _NAME.fullmatch(base):
        raise ConfigError("project.base must be the name of a branch")
    if not isinstance(minutes, int | float) or isinstance(minutes, bool) or minutes <= 0:
        raise ConfigError("checks.minutes must be a number above 0")
    agents = {name: _agent(name, table) for name, table in tables["agents"].items()}
    return Project(
        key,
        repo,
        _auto_merge(policy),
        architect,
        base,
        _flag(policy, "public_ok"),
        _flag(policy, "deploys"),
        _flag(policy, "copy_tickets"),
        _texts(tables["paths"], "paths", "sensitive"),
        _texts(tables["paths"], "paths", "cannot_undo"),
        _texts(tables["checks"], "checks", "commands"),
        minutes,
        {name: _qa(name, table) for name, table in tables["qa"].items()},
        _levels(_table(tables["import"], "levels")),
        agents,
        {Role(name): _pool(name, names, agents) for name, names in tables["roles"].items()},
        health_hours=_hours(policy),
        wiki=_wiki(project),
    )


def _qa(name: str, table: object) -> QaProfile:
    where = f"qa.{name}"
    if not isinstance(table, dict) or not _NAME.fullmatch(name):
        raise ConfigError("write a QA profile as [qa.NAME]")
    if unknown := table.keys() - {"command", "task", "minutes"}:
        raise ConfigError(f"unknown settings: {', '.join(f'{where}.{u}' for u in sorted(unknown))}")
    command, task, minutes = (
        table.get("command", ""),
        table.get("task", ""),
        table.get("minutes", 15),
    )
    if not isinstance(command, str) or not isinstance(task, str) or not (command or task):
        raise ConfigError(f"{where} needs a command, a task or both")
    if not isinstance(minutes, int | float) or isinstance(minutes, bool) or minutes <= 0:
        raise ConfigError(f"{where}.minutes must be a number above 0")
    return QaProfile(name, command, task, minutes)


def _flag(policy: Mapping[str, object], name: str) -> bool:
    if not isinstance(value := policy.get(name, False), bool):
        raise ConfigError(f"policy.{name} must be true or false")
    return value


def _wiki(project: Mapping[str, object]) -> str:
    """Only inside the repository: a page is as public as the changes that agents make with it."""
    value = project.get("wiki", "")
    if not isinstance(value, str) or value.startswith(("/", "~")) or ".." in Path(value).parts:
        raise ConfigError('project.wiki must be a folder in the repository, like "docs/wiki"')
    return value


def _hours(policy: Mapping[str, object]) -> float:
    value = policy.get("health_hours", 3)
    if not isinstance(value, int | float) or isinstance(value, bool) or value < 0:
        raise ConfigError("policy.health_hours must be a number, 0 for never")
    return value


def _texts(table: Mapping[str, object], where: str, name: str) -> tuple[str, ...]:
    found = table.get(name, [])
    if not isinstance(found, list) or not all(isinstance(t, str) and t for t in found):
        raise ConfigError(f"{where}.{name} must be a list of texts")
    return tuple(found)


def _pool(role: str, names: object, agents: Mapping[str, Candidate]) -> tuple[Candidate, ...]:
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ConfigError(f"roles.{role} must be a list of agents")
    if missing := [n for n in names if n not in agents]:
        raise ConfigError(f"roles.{role}: there is no [agents.{missing[0]}]")
    if len(set(names)) < len(names):
        raise ConfigError(f"roles.{role} lists an agent twice")
    if weak := too_weak(role, [agents[n] for n in names]):
        raise ConfigError(
            f"roles.{role}: {', '.join(weak)} is too weak to judge a change,"
            f" that needs level {JUDGES_FROM} or more"
        )
    return tuple(agents[n] for n in names)


def too_weak(role: str, agents: Iterable[Candidate]) -> list[str]:
    return [a.name for a in agents if role in JUDGES and a.level < JUDGES_FROM]


def _agent(name: str, table: object) -> Candidate:
    where = f"agents.{name}"
    if not isinstance(table, dict):
        raise ConfigError(f"write an agent as [{where}]")
    if unknown := table.keys() - {"provider", "model", "effort", "level"}:
        raise ConfigError(f"unknown settings: {', '.join(f'{where}.{u}' for u in sorted(unknown))}")
    texts = {key: table.get(key, "") for key in ("provider", "model", "effort")}
    for key, text in texts.items():
        optional = key == "effort" and text == ""
        if not isinstance(text, str) or not (optional or _NAME.fullmatch(text)):
            raise ConfigError(f"{where}.{key} is missing or has characters it must not have")
    level = table.get("level")
    if type(level) is not int or not 1 <= level <= MAX_LEVEL:
        raise ConfigError(f"{where}.level must be 1 to {MAX_LEVEL}")
    return Candidate(name, level=level, **texts)


def _table(doc: Mapping[str, object], name: str) -> Mapping[str, object]:
    table = doc.get(name, {})
    if not isinstance(table, dict):
        raise ConfigError(f"{name} must be a table")
    return table


def _auto_merge(policy: Mapping[str, object]) -> frozenset[Lane]:
    lanes = policy.get("auto_merge")
    if lanes is None:
        return AUTO_MERGE
    names = [lane.value for lane in Lane]
    if not isinstance(lanes, list) or any(lane not in names for lane in lanes):
        raise ConfigError(f"policy.auto_merge may list {', '.join(names)}")
    return frozenset(Lane(lane) for lane in lanes)


def _levels(table: Mapping[str, object]) -> dict[str, int]:
    out = {}
    for label, level in table.items():
        if type(level) is not int or not 1 <= level <= 3:
            raise ConfigError(f"import.levels: {label} must be 1, 2 or 3")
        out[label] = level
    return out
