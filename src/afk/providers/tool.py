"""What every coding tool has in common, and how one is started.

An agent never gets the owner's GitHub sign-in: it starts with a small environment of its own, git
has no credentials, `gh` has an empty folder, and its box keeps the files with keys closed. Pushing,
committing and commenting are left to afk.
"""

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from afk.config.machine import Provider
from afk.domain.staffing import Window
from afk.machine.keeper import kept
from afk.machine.processes import ENDED, LeftOver, end_group, end_left_over, ended_with, remember
from afk.providers.box import Box, Gap, own_folder

KEEP = ("HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "USER", "LOGNAME", "SHELL")
# A service started at login has a short PATH.
PLACES = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin")
NO_GIT_LOGIN = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ASKPASS": "false",
    "GIT_SSH_COMMAND": "false",
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "credential.helper",
    "GIT_CONFIG_VALUE_0": "",
}
WATCH = 60.0  # seconds between two looks at the usage while an agent runs
Event = Mapping[str, Any]


class ToolError(RuntimeError):
    """The tool is missing, not signed in, or its answer cannot be understood."""


class Outcome(StrEnum):
    OK = "ok"
    LIMIT = "limit"  # the plan is used up
    UNAVAILABLE = "unavailable"  # tool, service or server cannot be reached
    TIMEOUT = "timeout"
    FAILED = "failed"


@dataclass(frozen=True)
class Job:
    prompt: str
    model: str
    folder: Path
    logs: Path  # an own folder for this run
    effort: str = ""
    writes: bool = False
    private: tuple[str, ...] = ()  # places closed to it besides the usual ones
    total: float = 2 * 3600  # seconds
    silent: float = 35 * 60  # without any output; a local model may think for half an hour


@dataclass(frozen=True)
class Reply:
    outcome: Outcome
    text: str = ""
    error: str = ""
    resets_at: float | None = None  # with LIMIT, when the tool says so
    input_tokens: int = 0  # cached ones included
    output_tokens: int = 0
    cached_tokens: int | None = None  # of the input, read again for little; None: not said
    by_afk: bool = False  # with LIMIT: afk stopped it, the service did not say so


class Tool(Protocol):
    program: str
    efforts: tuple[str, ...]
    own_settings: tuple[str, ...]  # variables that say where it keeps its sign-in
    can_write: bool  # roles that write code may use it

    def command(self, job: Job, box: Box, program: str) -> list[str]:
        """Starts it in its box and without questions. The prompt comes on standard input."""

    def gaps(self, box: Box, program: str, env: Mapping[str, str]) -> dict[Gap, list[str]]:
        """What gets out of the same box. Found out without a model."""

    def access(self, provider: Provider, context: int, own: Path | None) -> dict[str, str]:
        """The variables that lead to the provider. `context`: the server's window, 0: unknown."""

    def reply(self, events: Sequence[Event]) -> Reply:
        """The result, from the lines it printed."""

    def pays(self, event: Event) -> bool:
        """The line says that the plan is used up and the run goes on for money."""

    def usage(self, env: Mapping[str, str], now: float) -> list[Window]:
        """What is used of the plan. Costs nothing. ToolError when it cannot be read."""

    def models(self, env: Mapping[str, str]) -> dict[str, tuple[str, ...]]:
        """The models the service offers with their efforts. Empty: the tool cannot say."""


def environment(
    tool: Tool, provider: Provider, parent: Mapping[str, str], own: Path | None = None
) -> dict[str, str]:
    """`own`: the agent's folder. None for a question to the tool itself, without a model."""
    env = {k: parent[k] for k in (*KEEP, *tool.own_settings) if parent.get(k)}
    path = parent.get("PATH", "").split(os.pathsep)
    path += [p for p in (os.path.expanduser(p) for p in PLACES) if p not in path]  # noqa: PTH111
    env["PATH"] = os.pathsep.join(filter(None, path))
    context = 0
    if provider.url:
        context = max((m.context for m in served(provider).values()), default=0)
    if own:
        env["GH_CONFIG_DIR"] = str(own / "no-login")
    return env | NO_GIT_LOGIN | tool.access(provider, context, own)


def program(tool: Tool, env: Mapping[str, str]) -> str:
    found = shutil.which(tool.program, path=env["PATH"])
    if not found:
        raise ToolError(f"{tool.program} is not installed")
    return found


def talk(tool: Tool, prompt: str, env: Mapping[str, str]) -> list[str]:
    """Opens it for the owner, in the owner's own setup. All of them take the first words so."""
    return [program(tool, env), prompt]


def ask(command: Sequence[str], env: Mapping[str, str], cwd: Path | None = None) -> str:
    """Runs a short command of a tool and returns what it prints."""
    try:
        done = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=cwd,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ToolError(str(error)) from None
    if done.returncode:
        said = (done.stderr or done.stdout).strip()[:300]
        raise ToolError(said or f"{command[0]} ended with {done.returncode}")
    return done.stdout


def document(text: str) -> dict[str, Any]:
    try:
        found = json.loads(text)
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise ToolError("the answer is no JSON object")
    return found


# ---------------------------------------------------------------------------- model servers


FOR_MONEY = "stopped: it went on for money"


@dataclass(frozen=True)
class Served:
    context: int = 0
    efforts: tuple[str, ...] = ()  # empty: the server does not say


def served(provider: Provider) -> dict[str, Served]:
    """The models of a server, from its list in the common /v1/models form."""
    request = urllib.request.Request(  # noqa: S310  the configuration allows only http and https
        f"{provider.url}/v1/models",
        headers={"Authorization": f"Bearer {provider.secret() or 'local'}"},
    )
    # Straight to the server, never through a proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=5) as answer:
            listed = document(answer.read().decode("utf-8", "replace")).get("data")
    except urllib.error.HTTPError as error:
        error.close()
        why = "refuses the key" if error.code in {401, 403} else f"answers {error.code}"
        raise ToolError(f"{provider.url} {why}") from None
    except OSError as error:
        raise ToolError(f"{provider.url} cannot be reached: {error}") from None
    models = [m for m in listed if isinstance(m, dict)] if isinstance(listed, list) else []
    return {
        str(m.get("id")): Served(
            int(m.get("max_model_len") or m.get("context_length") or 0),
            tuple((m.get("reasoning") or {}).get("efforts") or ()),
        )
        for m in models
    }


# ------------------------------------------------------------------------------ one run


def box_of(provider: Provider, job: Job, env: Mapping[str, str]) -> Box:
    return Box(
        home=Path(env.get("HOME") or Path.home()),
        folder=job.folder.resolve(),
        own=own_folder(job.logs),
        writes=job.writes,
        private=job.private,
        server=provider.url,
        keychain=not provider.url and not provider.key_file,
        temporary=Path(env["TMPDIR"]) if env.get("TMPDIR") else None,
    )


def gaps(
    tool: Tool, provider: Provider, job: Job, parent: Mapping[str, str]
) -> dict[Gap, list[str]]:
    """What an agent could get at. Tries it in the agent's own box, without a model."""
    box = box_of(provider, job, parent)
    env = environment(tool, provider, parent, box.own)
    return tool.gaps(box, program(tool, env), env)


def run(
    tool: Tool,
    provider: Provider,
    job: Job,
    parent: Mapping[str, str],
    used_up: Callable[[], str] = lambda: "",
    slot: int | None = None,
) -> Reply:
    """Runs one agent to its end. Prompt, output and errors stay in the job's log folder.

    `used_up` is asked every minute and says why the plan has nothing left. The run stops then,
    because some accounts would go on for money. `slot`: an open file that the agent's keeper holds.
    """
    job.logs.mkdir(parents=True, exist_ok=True)
    box = box_of(provider, job, parent)
    try:
        env = environment(tool, provider, parent, box.own)
        command = tool.command(job, box, program(tool, env))
    except ToolError as error:
        return Reply(Outcome.UNAVAILABLE, error=str(error))
    (job.logs / "prompt.md").write_text(job.prompt, encoding="utf-8")
    out, errors = _output(job)
    (job.logs / ENDED).unlink(missing_ok=True)
    with (
        (job.logs / "prompt.md").open("rb") as prompt,
        out.open("wb") as events,
        errors.open("wb") as problems,
        subprocess.Popen(
            kept(command, job.logs / ENDED, job.total + 60),
            stdin=prompt,
            stdout=events,
            stderr=problems,
            env=env,
            cwd=job.folder,
            start_new_session=True,
            pass_fds=() if slot is None else (slot,),
        ) as process,
    ):
        remember(process.pid, job.logs)
        try:
            late, spent = _wait(process, job, tool, used_up)
        finally:
            end_group(process)
    return _result(tool, job, late, spent)


def go_on(tool: Tool, job: Job, since: float, used_up: Callable[[], str] = lambda: "") -> Reply:
    """The same for an agent that runs already or has ended, since so many seconds."""
    late, spent = _wait(LeftOver(job.logs), job, tool, used_up, since)
    end_left_over(job.logs)
    return _result(tool, job, late, spent)


def _output(job: Job) -> tuple[Path, Path]:
    return job.logs / "events.jsonl", job.logs / "errors.log"


def _result(tool: Tool, job: Job, late: str, spent: str) -> Reply:
    out, errors = _output(job)
    code = ended_with(job.logs)
    reply = tool.reply(_events(out))
    if spent:
        by_afk = spent != FOR_MONEY
        return Reply(Outcome.LIMIT, reply.text, spent, reply.resets_at, by_afk=by_afk)
    if late:
        return Reply(Outcome.TIMEOUT, reply.text, late)
    ended = "was ended" if code is None else f"ended with {code}"
    if reply.outcome is Outcome.OK and code != 0:
        return Reply(Outcome.FAILED, reply.text, ended)
    if reply.outcome is Outcome.FAILED and not reply.error:
        said = errors.read_text(encoding="utf-8", errors="replace").strip()[-500:]
        return Reply(Outcome.FAILED, reply.text, said or ended)
    return reply


def _wait(
    process: subprocess.Popen[bytes] | LeftOver,
    job: Job,
    tool: Tool,
    used_up: Callable[[], str],
    since: float = 0,
) -> tuple[str, str]:
    """Why it took too long, and why the plan is used up. Both empty: it ended by itself."""
    heard = asked = time.monotonic()
    start, size, files = heard - since, 0, _output(job)
    with files[0].open("rb") as events:
        rest = b""
        while True:
            try:
                process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                pass
            else:
                return "", ""
            now = time.monotonic()
            if (grown := sum(f.stat().st_size for f in files)) != size:
                size, heard = grown, now
                *lines, rest = (rest + events.read()).split(b"\n")
                if any(tool.pays(e) for e in _parsed(b"\n".join(lines).decode("utf-8", "replace"))):
                    return "", FOR_MONEY
            if now - asked > WATCH:
                asked = now
                if spent := used_up():
                    return "", f"stopped: {spent}"
            if now - start > job.total:
                return f"stopped after {job.total:.0f} seconds", ""
            if now - heard > job.silent:
                return f"stopped after {job.silent:.0f} seconds without output", ""


def _events(path: Path) -> list[Event]:
    return _parsed(path.read_text(encoding="utf-8", errors="replace"))


def _parsed(text: str) -> list[Event]:
    found: list[Event] = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            found.append(event)
    return found
