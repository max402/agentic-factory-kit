"""xAI's Grok Build.

It works in a background service, which a box around the program does not reach, and its own
sandbox did not stop a write on macOS. So it gets only tools that read, and no shell.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path

from afk.config.machine import Provider
from afk.domain.staffing import Window
from afk.providers.box import Box, Gap
from afk.providers.tool import Event, Job, Outcome, Reply, ToolError, ask, document
from afk.providers.tool import program as find_program

READ = "Read,Grep,Glob"
LENGTHS = {"daily": 86400, "weekly": 7 * 86400, "monthly": 30 * 86400}
_LIMIT = re.compile(r"rate.?limit|quota|usage limit|\b429\b|too many requests", re.IGNORECASE)
_AWAY = re.compile(r"network|connect|timed out|\b50[0-9]\b", re.IGNORECASE)


class Grok:
    program = "grok"
    efforts: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
    own_settings: tuple[str, ...] = ("GROK_HOME",)
    can_write = False

    def command(self, job: Job, box: Box, program: str) -> list[str]:
        command = [program, "-p", "--output-format", "stream-json", "--no-auto-update"]
        command += ["-m", job.model, "--no-memory", "--disable-web-search", "--deny", "MCPTool"]
        if job.effort:
            command += ["--effort", job.effort]
        command += ["--permission-mode", "plan", "--tools", READ]
        command += [part for p in box.closed() for part in ("--deny", f"Read({p}/**)")]
        return [*command, "--cwd", str(job.folder)]

    def gaps(
        self,
        box: Box,  # noqa: ARG002
        program: str,  # noqa: ARG002
        env: Mapping[str, str],  # noqa: ARG002
    ) -> dict[Gap, list[str]]:
        return {Gap.FILES: ["this tool cannot show that it keeps them closed"]}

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
        end = next((e for e in reversed(events) if e.get("type") in {"result", "error"}), None)
        if end is None:
            return Reply(Outcome.FAILED)
        if end.get("type") == "error" or end.get("is_error"):
            said = str(end.get("message") or end.get("result") or end.get("errors") or "")
            if _LIMIT.search(said):
                return Reply(Outcome.LIMIT, "", said)
            return Reply(Outcome.UNAVAILABLE if _AWAY.search(said) else Outcome.FAILED, "", said)
        # The result runs all messages together. The last one is the answer.
        texts = [
            "".join(p.get("text") or "" for p in (e.get("message") or {}).get("content") or ())
            for e in events
            if e.get("type") == "assistant"
        ]
        text = next((t for t in reversed(texts) if t), str(end.get("result") or ""))
        used = end.get("usage") or {}
        read = sum(used.get(k) or 0 for k in ("inputTokens", "cacheReadTokens", "cacheWriteTokens"))
        written = used.get("outputTokens") or 0
        return Reply(Outcome.OK, text, "", None, read, written, used.get("cacheReadTokens"))

    def pays(self, event: Event) -> bool:  # noqa: ARG002
        return False  # it does not say so

    def usage(self, env: Mapping[str, str], now: float) -> list[Window]:  # noqa: ARG002
        got = document(ask([find_program(self, env), "usage", "--json"], env))
        used, period = got.get("usedPercent"), str(got.get("period") or "plan")
        if not isinstance(used, int | float):
            raise ToolError(str(got.get("partialFailure") or "it names no limit of a plan"))
        try:
            resets = datetime.fromisoformat(str(got.get("resetsAt"))).timestamp()
        except ValueError:
            resets = None
        # It can go on for money when the plan is used up. afk stops at the plan.
        out = str(got.get("status") or "ok") != "ok"
        return [Window(period, 100 if out else float(used), resets, LENGTHS.get(period))]

    def models(self, env: Mapping[str, str]) -> dict[str, tuple[str, ...]]:
        page = ask([find_program(self, env), "models"], env)
        return dict.fromkeys(re.findall(r"^\s*[-*] (\S+)", page, re.MULTILINE), ())
