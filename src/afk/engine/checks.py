"""Runs the project's checks. They start code that an agent wrote, so they run in a box too."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from afk.config.machine import Machine, machine_file, state_folder
from afk.config.project import Project
from afk.domain.history import Ci
from afk.machine.processes import run_logged
from afk.machine.slots import INSIDE, slot
from afk.providers.box import SANDBOX, Box, Gap, own_folder
from afk.providers.tool import KEEP, NO_GIT_LOGIN

TAIL = 6000  # characters of the output that agents get to read


@dataclass(frozen=True)
class Checked:
    ci: Ci
    output: str = ""


def run_checks(
    project: Project, machine: Machine, env: Mapping[str, str], folder: Path, logs: Path
) -> Checked:
    """One after the other until one fails. Takes a place among the heavy jobs."""
    logs.mkdir(parents=True, exist_ok=True)
    if not SANDBOX.exists() and not set(Gap) <= machine.accepted_gaps:
        return Checked(Ci.ENVIRONMENT, "this system has no box for the checks")
    own = own_folder(logs)
    private = (*machine.private(), str(state_folder(env)), str(machine_file(env).parent))
    box = Box(
        home=Path(env.get("HOME") or Path.home()),
        folder=folder.resolve(),
        own=own,
        writes=True,
        server="http://localhost",  # other programs on this machine, not the network
        private=private,
        temporary=Path(env["TMPDIR"]) if env.get("TMPDIR") else None,
    )
    child = {k: env[k] for k in (*KEEP, "PATH") if env.get(k)} | NO_GIT_LOGIN
    child |= {INSIDE: "1", "CI": "1", "GH_CONFIG_DIR": str(own / "no-login")}
    with slot(state_folder(env) / "slots", "heavy", machine.heavy_jobs, wait=1.0):
        for command in project.checks:
            with (logs / "output.log").open("a", encoding="utf-8") as out:
                out.write(f"$ {command}\n")
            inside = box.wrap(["/bin/sh", "-c", command])
            code = run_logged(inside, folder, child, logs, project.check_minutes * 60)
            if code != 0:
                why = f"ended with {code}" if code is not None else "took too long"
                return Checked(Ci.FAILED, f"{_tail(logs)}\n[{command}: {why}]")
    return Checked(Ci.GREEN, _tail(logs))


def _tail(logs: Path) -> str:
    text = (logs / "output.log").read_text(encoding="utf-8", errors="replace")
    return text[-TAIL:]


def has_room(path: Path, least: int) -> bool:
    path.mkdir(parents=True, exist_ok=True)
    space = os.statvfs(path)
    return space.f_bavail * space.f_frsize >= least
