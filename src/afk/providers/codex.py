"""OpenAI's Codex."""

import json
import re
import selectors
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from afk.config.machine import Provider
from afk.domain.staffing import Window
from afk.providers.box import SECURITY, Box, Gap, probe, probe_command
from afk.providers.tool import Event, Job, Outcome, Reply, ToolError
from afk.providers.tool import program as find_program

_LIMIT = re.compile(r"usage limit|rate.?limit|quota", re.IGNORECASE)
_AWAY = re.compile(
    r"stream disconnected|error sending request|\b50[0-9]\b|\b429\b|too many requests|timed out"
    r"|\b401\b|unauthorized",
    re.IGNORECASE,
)


class Codex:
    program = "codex"
    efforts: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max", "ultra")
    own_settings: tuple[str, ...] = ("CODEX_HOME",)
    can_write = True

    def command(self, job: Job, box: Box, program: str) -> list[str]:
        command = [program, "exec", "--json", "--ephemeral"]
        command += ["--ignore-user-config", "--ignore-rules", "--skip-git-repo-check"]
        command += [*_profile(box), "-c", 'approval_policy="never"', "-m", job.model]
        if job.effort:
            command += ["-c", f"model_reasoning_effort={json.dumps(job.effort)}"]
        return [*command, "-C", str(job.folder), "-"]

    def gaps(self, box: Box, program: str, env: Mapping[str, str]) -> dict[Gap, list[str]]:
        inside = [program, "sandbox", *_profile(box), "--", *probe_command(box, commands=True)]
        return probe(inside, box, env)

    def access(
        self,
        provider: Provider,
        context: int,  # noqa: ARG002
        own: Path | None,  # noqa: ARG002
    ) -> dict[str, str]:
        if provider.url or provider.key_file:
            raise ToolError(f"{self.program} works only with its own sign-in")
        return {}

    def reply(self, events: Sequence[Event]) -> Reply:
        items = [e.get("item") or {} for e in events if e.get("type") == "item.completed"]
        texts = [i.get("text") or "" for i in items if i.get("type") == "agent_message"]
        text = texts[-1] if texts else ""
        end = next((e for e in reversed(events) if e.get("type") == "turn.completed"), None)
        if end is not None:
            used = end.get("usage") or {}
            tokens = (used.get("input_tokens") or 0, used.get("output_tokens") or 0)
            return Reply(Outcome.OK, text, "", None, *tokens, used.get("cached_input_tokens"))
        errors = [
            str(e.get("message") or (e.get("error") or {}).get("message") or "")
            for e in events
            if e.get("type") in {"error", "turn.failed"}
        ]
        said = errors[-1] if errors else ""
        if _LIMIT.search(said):
            return Reply(Outcome.LIMIT, text, said)
        return Reply(Outcome.UNAVAILABLE if _AWAY.search(said) else Outcome.FAILED, text, said)

    def pays(self, event: Event) -> bool:  # noqa: ARG002
        return False  # it does not say so

    def usage(self, env: Mapping[str, str], now: float) -> list[Window]:  # noqa: ARG002
        got = self._call(env, "account/rateLimits/read")
        limits = (got.get("rateLimitsByLimitId") or {}).get("codex") or got.get("rateLimits") or {}
        windows = []
        for part in filter(None, (limits.get("primary"), limits.get("secondary"))):
            length = 60 * (part.get("windowDurationMins") or 0)
            name = "weekly" if length >= 6 * 86400 else f"{length // 3600} hour"
            used = float(part.get("usedPercent") or 0)
            windows.append(Window(name, used, part.get("resetsAt"), length or None))
        if limits.get("rateLimitReachedType") or got.get("ordinaryUsageAllowed") is False:
            resets = [w.resets_at for w in windows if w.used >= 100 and w.resets_at]
            windows.append(Window("plan", 100, max(resets, default=None)))
        if not windows:
            raise ToolError("it names no limits; is it signed in with a plan?")
        return windows

    def models(self, env: Mapping[str, str]) -> dict[str, tuple[str, ...]]:
        return {
            m["id"]: tuple(e["reasoningEffort"] for e in m.get("supportedReasoningEfforts") or ())
            for m in self._call(env, "model/list").get("data") or ()
        }

    def _call(self, env: Mapping[str, str], method: str) -> dict[str, Any]:
        """One question to the tool's own server, one JSON message per line."""
        hello = {"clientInfo": {"name": "afk", "title": "afk", "version": "0"}}
        with subprocess.Popen(
            [find_program(self, env), "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        ) as process:
            try:
                _send(process, {"id": 1, "method": "initialize", "params": hello})
                _answer(process, 1)
                _send(process, {"method": "initialized"})
                _send(process, {"id": 2, "method": method, "params": {}})
                return _answer(process, 2)
            except OSError as error:
                raise ToolError(f"{self.program} app-server: {error}") from None
            finally:
                process.kill()


def _profile(box: Box) -> list[str]:
    """Its own sandbox, which cannot be put into another one: no network, and closed places."""
    places = {str(p): "deny" for p in (*box.closed(), Path(SECURITY))}
    places |= {str(p): "read" for p in box.git()}
    table = ", ".join(f"{json.dumps(p)} = {json.dumps(how)}" for p, how in places.items())
    base = ":workspace" if box.writes else ":read-only"
    settings = [
        'default_permissions="afk"',
        f"permissions.afk.extends={json.dumps(base)}",
        f"permissions.afk.filesystem={{{table}}}",
    ]
    return [part for setting in settings for part in ("-c", setting)]


def _send(process: subprocess.Popen[bytes], message: Mapping[str, object]) -> None:
    assert process.stdin is not None  # noqa: S101  opened as a pipe above
    process.stdin.write(json.dumps(message).encode() + b"\n")
    process.stdin.flush()


def _answer(process: subprocess.Popen[bytes], number: int) -> dict[str, Any]:
    assert process.stdout is not None  # noqa: S101
    end = time.monotonic() + 25
    rest = b""
    with selectors.DefaultSelector() as ready:
        ready.register(process.stdout, selectors.EVENT_READ)
        while (left := end - time.monotonic()) > 0:
            if not ready.select(left):
                continue
            chunk = process.stdout.read1()  # type: ignore[attr-defined]
            if not chunk:
                raise ToolError("codex app-server ended; is it signed in?")
            *lines, rest = (rest + chunk).split(b"\n")
            for line in filter(None, lines):
                message = json.loads(line)
                if message.get("id") == number and "error" in message:
                    raise ToolError(f"codex app-server: {str(message['error'])[:300]}")
                if message.get("id") == number and isinstance(message.get("result"), dict):
                    return dict(message["result"])
    raise ToolError("codex app-server did not answer in time")
