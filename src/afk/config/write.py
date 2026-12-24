"""Writes the configuration files that `afk init` makes."""

import json
import re
from collections.abc import Iterable, Mapping

from afk.config.machine import Provider
from afk.config.project import Project

Block = tuple[str, Mapping[str, object]]


def project_text(project: Project) -> str:
    blocks: list[Block] = [
        ("[project]", _changed(project, "key", "repo", "base")),
        (
            "[policy]",
            {
                "auto_merge": sorted(project.auto_merge),
                "architect_on_standard": project.architect_on_standard,
                **_changed(project, "public_ok", "deploys", "copy_tickets", "health_hours"),
            },
        ),
    ]
    checks: dict[str, object] = {"commands": project.checks} if project.checks else {}
    if project.check_minutes != Project("").check_minutes:
        checks["minutes"] = project.check_minutes
    for head, body in (
        ("[paths]", _changed(project, "sensitive", "cannot_undo")),
        ("[checks]", checks),
    ):
        if body:
            blocks.append((head, body))
    for profile in project.qa.values():
        body = {"command": profile.command, "task": profile.task, "minutes": profile.minutes}
        blocks.append((f"[qa.{_key(profile.name)}]", {k: v for k, v in body.items() if v}))
    if project.levels:
        blocks.append(("[import.levels]", project.levels))
    if project.roles:
        blocks.append(("[roles]", {r.value: [c.name for c in p] for r, p in project.roles.items()}))
    for name, c in project.agents.items():
        entry = {"provider": c.provider, "model": c.model, "effort": c.effort, "level": c.level}
        blocks.append((f"[agents.{_key(name)}]", {k: v for k, v in entry.items() if v != ""}))
    return _text(blocks)


def _changed(project: Project, *names: str) -> dict[str, object]:
    usual = Project("")
    return {n: v for n in names if (v := getattr(project, n)) != getattr(usual, n)}


def provider_text(provider: Provider) -> str:
    plain = Provider(provider.name, provider.name)
    settings = {k: v for k, v in vars(provider).items() if v != getattr(plain, k)}
    return _text([(f"[providers.{provider.name}]", settings)])


def _text(blocks: Iterable[Block]) -> str:
    # A JSON text, number, truth value or list of texts is written the same way in TOML.
    return "\n".join(
        "\n".join([head, *(f"{_key(k)} = {json.dumps(v)}" for k, v in body.items()), ""])
        for head, body in blocks
    )


def _key(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name)
