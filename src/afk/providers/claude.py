"""Claude Code, for Anthropic's models and for model servers that speak the same protocol."""

import json
import re
import shlex
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from afk.config.machine import Provider
from afk.domain.staffing import Window
from afk.providers.box import Box, Gap, got_through, probe, probe_command
from afk.providers.rehearsal import rehearse
from afk.providers.tool import Event, Job, Outcome, Reply, ToolError, ask, document
from afk.providers.tool import program as find_program

READ = "Read,Grep,Glob"
WRITE = "Read,Edit,Write,Grep,Glob,Bash"
DENY = ",".join(
    f"Bash({c}:*)"
    for c in ("git push", "git worktree", "git config", "git credential", "gh", "security", "ssh")
)
_WINDOW = re.compile(
    r"^Current (session|week)(?: \(([^)]*)\))?: *([\d.]+)% used(?:.*?resets (.+))?$", re.MULTILINE
)
_RESET = re.compile(r"(\w{3}) (\d+)(?: at|,) (\d+)(?::(\d+))?\s*([ap]m) \(([^)]+)\)")
_LIMIT = re.compile(r"(hit|reached) your (\w+[ -]){0,3}limit|usage limit reached", re.IGNORECASE)
_AWAY = re.compile(
    r"unable to connect|connection (error|refused)|overloaded|timed out|\b429\b|rate.?limit"
    r"|\b401\b|/login",
    re.IGNORECASE,
)
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _own_box(box: Box) -> dict[str, object]:
    files = {
        "allowWrite": [str(p) for p in (box.own.resolve(), *box.writable())],
        "denyWrite": [str(p) for p in box.git()],
        "denyRead": [str(p) for p in box.closed()],
        "allowRead": [str(box.own.resolve())],
    }
    sandbox = {
        "enabled": True,
        "failIfUnavailable": True,
        "allowUnsandboxedCommands": False,
        "autoAllowBashIfSandboxed": True,
        "network": {"allowedDomains": [], "allowLocalBinding": True},
        "filesystem": files,
    }
    return {"sandbox": sandbox}


class Claude:
    program = "claude"
    efforts: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
    own_settings: tuple[str, ...] = ("CLAUDE_CONFIG_DIR",)
    can_write = True

    def command(self, job: Job, box: Box, program: str) -> list[str]:
        # Without the owner's settings, plugins, skills, servers and memory. The restricted mode
        # also keeps the file tools inside the folder. Nobody is there to answer a question.
        command = [program, "-p", "--output-format", "stream-json", "--verbose"]
        command += ["--safe-mode", "--restricted", "--strict-mcp-config", "--permission-prompts"]
        command += ["none", "--no-session-persistence", "--model", job.model]
        if job.effort:
            command += ["--effort", job.effort]
        if not job.writes:
            return box.wrap([*command, "--tools", READ])
        command += ["--tools", WRITE, "--permission-mode", "acceptEdits"]
        command += ["--allowedTools", WRITE, "--disallowedTools", DENY]
        if not box.keychain:
            return box.wrap(command)
        # It signs in through the keychain, which a box around it would have to leave open for the
        # agent's commands too. Its own box is around the commands only. One box excludes the other.
        return [*command, "--settings", json.dumps(_own_box(box))]

    def gaps(self, box: Box, program: str, env: Mapping[str, str]) -> dict[Gap, list[str]]:
        inside = probe_command(box, commands=box.writes)
        if not (box.writes and box.keychain):
            return probe(box.wrap(inside), box, env)
        command = self.command(Job("", "none", box.folder, box.own, writes=True), box, program)
        return got_through(rehearse(command, shlex.join(inside), env, box.folder))

    def access(self, provider: Provider, context: int, own: Path | None) -> dict[str, str]:
        secret = provider.secret()
        env = {"CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"}  # commands do not see the secret
        if own:
            env["TMPDIR"] = env["CLAUDE_CODE_TMPDIR"] = str(own / "tmp")
        if own and (provider.url or secret):
            env["CLAUDE_CONFIG_DIR"] = str(own / "settings")
        if not provider.url:
            return env | ({"CLAUDE_CODE_OAUTH_TOKEN": secret} if secret else {})
        env |= {
            "ANTHROPIC_BASE_URL": provider.url,
            "ANTHROPIC_AUTH_TOKEN": secret or "local",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            # A server may send nothing while its model thinks. The tool would start again.
            "CLAUDE_STREAM_IDLE_TIMEOUT_MS": "1800000",
            "API_FORCE_IDLE_TIMEOUT": "0",
            "NO_PROXY": "*",
        }
        if context:
            env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(
                context
            )
        return env

    def reply(self, events: Sequence[Event]) -> Reply:
        end = next((e for e in reversed(events) if e.get("type") == "result"), None)
        if end is None:
            return Reply(Outcome.FAILED)
        used = end.get("usage") or {}
        kinds = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        tokens = (sum(used.get(k) or 0 for k in kinds), used.get("output_tokens") or 0)
        cached = used.get("cache_read_input_tokens")
        text = str(end.get("result") or "")
        if not end.get("is_error"):
            return Reply(Outcome.OK, text, "", None, *tokens, cached)
        limits = [e.get("rate_limit_info") or {} for e in events if e.get("type") == LIMIT_EVENT]
        rejected = [i for i in limits if i.get("status") == "rejected"]
        if rejected or _LIMIT.search(text):
            resets = [i["resetsAt"] for i in rejected if i.get("resetsAt")]
            return Reply(Outcome.LIMIT, "", text, max(resets, default=None), *tokens, cached)
        status = end.get("api_error_status") or 0
        away = status >= 500 or status in PASSING or _AWAY.search(text)
        why = text or str(end.get("subtype") or "")
        return Reply(
            Outcome.UNAVAILABLE if away else Outcome.FAILED, "", why, None, *tokens, cached
        )

    def pays(self, event: Event) -> bool:
        info = event.get("rate_limit_info") if event.get("type") == LIMIT_EVENT else None
        return bool((info or {}).get("isUsingOverage"))

    def usage(self, env: Mapping[str, str], now: float) -> list[Window]:
        # Answered by the tool itself, without a model.
        command = [find_program(self, env), "-p", "/usage", "--output-format", "json"]
        page = str(document(ask(command, env, Path(tempfile.gettempdir()))).get("result") or "")
        windows = []
        for kind, scope, used, resets in _WINDOW.findall(page):
            model = "" if kind == "session" or scope in {"", "all models"} else scope
            name = "5 hour" if kind == "session" else f"weekly {model}".strip()
            length = 5 * 3600 if kind == "session" else 7 * 86400
            windows.append(Window(name, float(used), _moment(resets, now), length, model))
        if not any(not w.model for w in windows):
            raise ToolError("its usage page names no limits; is it signed in with a plan?")
        return windows

    def models(self, env: Mapping[str, str]) -> dict[str, tuple[str, ...]]:  # noqa: ARG002
        return {}


LIMIT_EVENT = "rate_limit_event"
PASSING = {401, 403, 408, 429}  # not the fault of the agent


def _moment(text: str, now: float) -> float | None:
    """`Dec 24 at 3:30am (Europe/Berlin)`: the next time that is."""
    match = _RESET.search(text)
    if not match or match[1] not in MONTHS:
        return None
    hour = int(match[3]) % 12 + (12 if match[5] == "pm" else 0)
    try:
        zone = ZoneInfo(match[6])
        today = datetime.fromtimestamp(now, UTC).astimezone(zone)
        moment = datetime(
            today.year,
            MONTHS.index(match[1]) + 1,
            int(match[2]),
            hour,
            int(match[4] or 0),
            tzinfo=zone,
        )
    except (ValueError, ZoneInfoNotFoundError):
        return None
    if moment < today - timedelta(days=180):  # in January, read in December
        moment = moment.replace(year=today.year + 1)
    return moment.timestamp()
