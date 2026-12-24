"""The project's configuration, `.afk/config.toml` in its main checkout.

A setting nobody knows is an error, so that a typing mistake never passes unnoticed.
"""

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from afk.domain.lanes import AUTO_MERGE
from afk.domain.tickets import Lane

FILE = Path(".afk") / "config.toml"
KNOWN = {
    "project": {"key", "repo"},
    "policy": {"auto_merge", "architect_on_standard"},
    "import": {"levels"},
}
_KEY = re.compile(r"[A-Z][A-Z0-9]{1,9}")
_REPO = re.compile(r"[\w.-]+/[\w.-]+")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Project:
    key: str  # in front of every ticket number
    repo: str = ""  # owner/name on GitHub; empty: a project without GitHub
    auto_merge: frozenset[Lane] = AUTO_MERGE
    architect_on_standard: bool = True
    # GitHub label -> the level an agent needs. Only the import uses it.
    levels: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Places:
    """Where afk keeps what belongs to a project but not into its checkout."""

    board: Path
    backups: Path

    @staticmethod
    def of(key: str, env: Mapping[str, str] = os.environ) -> "Places":
        home = Path(env.get("HOME") or Path.home())
        data = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
        state = Path(env.get("XDG_STATE_HOME") or home / ".local" / "state")
        name = key.lower()
        return Places(data / "afk" / name / "board.db", state / "afk" / "backups" / name)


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
            return parse(tomllib.load(file))
    except FileNotFoundError:
        raise ConfigError(f"{path} is missing") from None
    except (tomllib.TOMLDecodeError, ConfigError) as error:
        raise ConfigError(f"{path}: {error}") from None


def parse(doc: Mapping[str, object]) -> Project:
    tables = {name: _table(doc, name) for name in KNOWN}
    unknown = [name for name in doc if name not in KNOWN] + [
        f"{name}.{key}" for name, table in tables.items() for key in table if key not in KNOWN[name]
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
    return Project(
        key, repo, _auto_merge(policy), architect, _levels(_table(tables["import"], "levels"))
    )


def _table(doc: Mapping[str, object], name: str) -> Mapping[str, object]:
    table = doc.get(name, {})
    if not isinstance(table, dict):
        raise ConfigError(f"{name} must be a table")
    return table


def _auto_merge(policy: Mapping[str, object]) -> frozenset[Lane]:
    lanes = policy.get("auto_merge")
    if lanes is None:
        return AUTO_MERGE
    names = sorted(AUTO_MERGE)
    if not isinstance(lanes, list) or any(lane not in names for lane in lanes):
        raise ConfigError(f"policy.auto_merge may list {' and '.join(names)}")
    return frozenset(Lane(lane) for lane in lanes)


def _levels(table: Mapping[str, object]) -> dict[str, int]:
    out = {}
    for label, level in table.items():
        if type(level) is not int or not 1 <= level <= 3:
            raise ConfigError(f"import.levels: {label} must be 1, 2 or 3")
        out[label] = level
    return out
