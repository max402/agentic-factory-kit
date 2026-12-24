"""What this machine offers, `~/.config/afk/machine.toml`. All projects share it.

A provider that is not listed is the coding tool of that name with its own sign-in and with the
defaults below. So the file is needed only for model servers and for other limits.
"""

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from afk.config.project import ConfigError

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
_TYPES: dict[object, tuple[type, ...]] = {str: (str,), int: (int,), float: (int, float)}


@dataclass(frozen=True)
class Provider:
    """One plan or one model server."""

    name: str
    tool: str  # the coding tool that talks to it
    url: str = ""  # a model server; empty: the tool's own service and sign-in
    key_file: str = ""  # with the server's key or the service's token, readable only by the user
    slots: int = 0  # how many agents at once; 0: no limit
    keep_free: float = 0  # percent of the plan afk leaves to the owner

    def secret(self) -> str:
        if not self.key_file:
            return ""
        path = Path(self.key_file).expanduser()
        try:
            if path.stat().st_mode & 0o077:
                raise ConfigError(f"{path} must be readable only by you: chmod 600")
            return path.read_text(encoding="utf-8").strip()
        except OSError as error:
            raise ConfigError(f"the key of {self.name}: {error}") from None


@dataclass(frozen=True)
class GithubApp:
    """One of afk's two identities on GitHub: one writes the code, the other approves it."""

    app: str  # its id or client id
    key_file: str


@dataclass(frozen=True)
class Machine:
    providers: Mapping[str, Provider] = field(default_factory=dict)
    heavy_jobs: int = 1  # builds, full tests, UI tests and containers at the same time
    # Ways out of an agent's box that the owner knows about, see `afk doctor`.
    accepted_gaps: frozenset[str] = frozenset()
    # Places closed to agents besides the usual ones and the key files above.
    closed: tuple[str, ...] = ()
    writer: GithubApp | None = None
    reviewer: GithubApp | None = None
    update_itself: bool = False  # follow the base branch of afk's own code

    def private(self) -> tuple[str, ...]:
        keys = [p.key_file for p in self.providers.values() if p.key_file]
        return (*self.closed, *keys, *(a.key_file for a in (self.writer, self.reviewer) if a))

    def provider(self, name: str) -> Provider:
        return self.providers.get(name) or Provider(name, name)


def machine_file(env: Mapping[str, str] = os.environ) -> Path:
    home = Path(env.get("HOME") or Path.home())
    return Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "afk" / "machine.toml"


def state_folder(env: Mapping[str, str] = os.environ) -> Path:
    home = Path(env.get("HOME") or Path.home())
    return Path(env.get("XDG_STATE_HOME") or home / ".local" / "state") / "afk"


def load_machine(path: Path) -> Machine:
    try:
        with path.open("rb") as file:
            return parse_machine(tomllib.load(file))
    except FileNotFoundError:
        return Machine()
    except (tomllib.TOMLDecodeError, ConfigError) as error:
        raise ConfigError(f"{path}: {error}") from None


def parse_machine(doc: Mapping[str, object]) -> Machine:
    known = {"accepted_gaps", "closed", "github", "heavy_jobs", "providers", "update_itself"}
    if unknown := doc.keys() - known:
        raise ConfigError(f"unknown settings: {', '.join(sorted(unknown))}")
    heavy, tables = doc.get("heavy_jobs", 1), doc.get("providers", {})
    if type(heavy) is not int or heavy < 1:
        raise ConfigError("heavy_jobs must be 1 or more")
    if not isinstance(update := doc.get("update_itself", False), bool):
        raise ConfigError("update_itself must be true or false")
    if not isinstance(tables, dict):
        raise ConfigError("write a provider as [providers.NAME]")
    providers = {name: _provider(name, table) for name, table in tables.items()}
    gaps, closed = _texts(doc, "accepted_gaps"), _texts(doc, "closed")
    writer, reviewer = _apps(doc.get("github", {}))
    return Machine(
        providers, heavy, frozenset(gaps), tuple(closed), writer, reviewer, update_itself=update
    )


def _apps(table: object) -> tuple[GithubApp | None, GithubApp | None]:
    if table == {}:
        return None, None
    names = ("writer", "reviewer")
    if not isinstance(table, dict) or table.keys() != set(names):
        raise ConfigError("[github] needs writer and reviewer")
    apps = []
    for name in names:
        entry = table[name]
        if not isinstance(entry, dict) or entry.keys() != {"app", "key_file"}:
            raise ConfigError(f'github.{name} must look like {{ app = "123", key_file = "..." }}')
        if not all(isinstance(v, str) and v for v in entry.values()):
            raise ConfigError(f"github.{name}: app and key_file must be texts")
        apps.append(GithubApp(**entry))
    if apps[0].app == apps[1].app:
        raise ConfigError("the writer and the reviewer must be two apps")
    return apps[0], apps[1]


def _texts(doc: Mapping[str, Any], name: str) -> list[str]:
    found = doc.get(name, [])
    if not isinstance(found, list) or not all(isinstance(t, str) and t for t in found):
        raise ConfigError(f"{name} must be a list of texts")
    return found


def _provider(name: str, table: object) -> Provider:
    where = f"providers.{name}"
    if not _NAME.fullmatch(name) or not isinstance(table, dict):
        raise ConfigError("write a provider as [providers.NAME], in small letters")
    kinds = {f.name: f.type for f in fields(Provider) if f.name != "name"}
    if unknown := table.keys() - kinds.keys():
        raise ConfigError(f"unknown settings: {', '.join(f'{where}.{u}' for u in sorted(unknown))}")
    for key, value in table.items():
        wanted = _TYPES[kinds[key]]
        if not isinstance(value, wanted) or isinstance(value, bool):
            raise ConfigError(f"{where}.{key} has the wrong type")
    made = Provider(**{"name": name, "tool": name, **table})
    if made.url and not re.fullmatch(r"https?://[^\s/]+", made.url):
        raise ConfigError(f'{where}.url must look like "http://127.0.0.1:8000"')
    if made.slots < 0 or not 0 <= made.keep_free < 100:
        raise ConfigError(f"{where}: slots must not be negative, keep_free is 0 to 99")
    return made
