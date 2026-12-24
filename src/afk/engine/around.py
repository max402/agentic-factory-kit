"""What the dashboard needs that is not on the board: files that the loop and the agents leave.

Only reads them. It asks no provider and takes no lock, so that looking never gets in the way.
"""

import json
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from afk.board.store import OpenStep
from afk.config.machine import Machine
from afk.config.project import Project
from afk.domain.planner import ACTIONS, Action
from afk.domain.staffing import Candidate, Window
from afk.engine.loop import Loop
from afk.engine.meter import Reading
from afk.machine.processes import AGENT


@dataclass(frozen=True)
class Runner:
    """Who works on a step, and since when."""

    agent: str
    begun: float


@dataclass(frozen=True)
class Plan:
    """What the last reading says about one provider."""

    name: str
    at: float  # of the reading, 0: there was none yet
    reading: Reading
    own_server: bool = False  # it has slots, not a plan


@dataclass(frozen=True)
class Around:
    project: Project
    now: float
    process: int = 0  # of the loop, 0: it does not run
    paused: bool = False
    plans: tuple[Plan, ...] = ()
    machine: Machine = field(default_factory=Machine)
    # Not the one that runs, only one to ask why a ticket waits and what comes next.
    loop: Loop | None = None

    def name(self, number: int) -> str:
        return f"{self.project.key}-{number}"


def look_around(
    project: Project, machine: Machine, state: Path, loop: Loop | None = None
) -> Around:
    """`state`: afk's state folder."""
    own = state / "loops" / project.key.lower()
    names = dict.fromkeys(a.provider for a in project.agents.values())
    return Around(
        project,
        time.time(),
        _process(own / "loop.pid"),
        (own / "paused").exists(),
        tuple(_plan(state / "usage", name, machine) for name in names),
        machine,
        loop,
    )


def runner(step: OpenStep) -> Runner | None:
    """None: no agent, or it has not started yet."""
    if not step.logs:
        return None
    found = _json(Path(step.logs) / AGENT)
    try:
        return Runner(str(found["agent"]["name"]), float(found["begun"]))
    except (KeyError, TypeError, ValueError):
        return None


def role_of(step: OpenStep, agent: str, project: Project) -> str:
    """A build may also be done by a senior, and the step does not say so."""
    role = ACTIONS[Action(step.action)][0]
    if role is None or any(c.name == agent for c in project.roles.get(role, ())):
        return role.value if role else ""
    pools = project.roles.items()
    return next((r.value for r, pool in pools if any(c.name == agent for c in pool)), role.value)


def blocked(agent: Candidate, around: Around) -> str:
    """Why the agent's plan lets nothing start, as far as the last reading says."""
    plan = next((p for p in around.plans if p.name == agent.provider), None)
    if plan is None or plan.own_server or not plan.at:
        return ""
    provider = around.machine.provider(agent.provider)
    return plan.reading.offer(provider, agent.model, around.now).blocked


def _process(file: Path) -> int:
    try:
        pid = int(file.read_text(encoding="utf-8"))
        os.kill(pid, 0)  # only asks whether it is there
    except (OSError, ValueError):
        return 0
    return pid


def _plan(folder: Path, name: str, machine: Machine) -> Plan:
    if machine.provider(name).url:
        return Plan(name, 0, Reading(), own_server=True)
    saved = _json(folder / f"{name}.json")
    try:
        windows = tuple(Window(**w) for w in saved.get("windows", ()))
        reading = Reading(
            windows,
            str(saved.get("unknown", "")),
            float(saved.get("pause", 0)),
            saved.get("models", {}),
        )
        return Plan(name, float(saved.get("at", 0)), reading)
    except (TypeError, ValueError):
        return Plan(name, 0, Reading(unknown="the last reading makes no sense"))


def _json(file: Path) -> Mapping[str, Any]:
    """The loop may be writing it at this moment, so a broken one is looked at again."""
    for _ in range(3):
        try:
            found = json.loads(file.read_text(encoding="utf-8") or "{}")
        except OSError:
            return {}
        except ValueError:
            time.sleep(0.02)
        else:
            return found if isinstance(found, dict) else {}
    return {}
