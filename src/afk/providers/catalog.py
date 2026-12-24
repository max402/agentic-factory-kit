"""The coding tools afk knows, and the models `afk init` suggests for each role."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from afk.config.machine import Provider
from afk.domain.lifecycle import Role
from afk.providers.claude import Claude
from afk.providers.codex import Codex
from afk.providers.grok import Grok
from afk.providers.tool import Tool, ToolError

TOOLS: Mapping[str, Tool] = {"claude": Claude(), "codex": Codex(), "grok": Grok()}
FOR_SERVERS = "claude"  # the tool that talks to a model server


@dataclass(frozen=True)
class Model:
    name: str
    level: int


# The strong model of each service, then the normal one.
HOSTED: Mapping[str, tuple[Model, Model]] = {
    "claude": (Model("claude-opus-5-6", 4), Model("claude-sonnet-5-6", 3)),
    "codex": (Model("gpt-6.3-astra", 4), Model("gpt-6.2-sol", 3)),
    "grok": (Model("grok-4.7", 3), Model("grok-4.6", 2)),
}
SERVED_LEVEL = 1
# Role -> which of the two and with how much effort, in order of preference.
WANTED: Mapping[Role, Sequence[tuple[int, str]]] = {
    Role.ARCHITECT: [(0, "medium")],
    Role.ANALYST: [(1, "medium")],
    Role.DEV: [],
    Role.SENIOR_DEV: [(1, "high")],
    Role.REVIEWER: [(1, "low"), (0, "medium")],  # the second for changes by a senior
    Role.QA: [],
}


# Folders with which a tool is steered. A change there may loosen a guard, so its merge waits.
STEERING = (".claude/*", "*/.claude/*", ".codex/*", ".grok/*", ".mcp.json")


def tool_of(provider: Provider) -> Tool:
    if provider.tool not in TOOLS:
        raise ToolError(f"{provider.name}: unknown tool {provider.tool}; there is {_or(TOOLS)}")
    return TOOLS[provider.tool]


def _or(names: Mapping[str, object]) -> str:
    return ", ".join(names)
