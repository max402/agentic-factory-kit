"""Finds an agent for a role and runs it."""

import json
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from afk.config.machine import Machine, Provider, machine_file, state_folder
from afk.config.project import ConfigError, Project
from afk.domain.lifecycle import Role
from afk.domain.staffing import Candidate, Offer, able, independent, ranked, reviewers
from afk.engine.meter import Meter, Reading
from afk.machine.processes import AGENT, end_left_over, goes_on
from afk.machine.slots import NO_LIMIT, slot_file
from afk.providers.box import Gap
from afk.providers.catalog import tool_of
from afk.providers.tool import (
    Job,
    Outcome,
    Reply,
    ToolError,
    environment,
    gaps,
    go_on,
    program,
    run,
    served,
)

WRITES = {Role.DEV, Role.SENIOR_DEV}
COMMANDS = WRITES | {Role.QA}  # may run programs in the checkout; all others only read


class Nobody(RuntimeError):
    """No agent of the pool may or can start now."""


@dataclass(frozen=True)
class Task:
    role: Role
    prompt: str
    folder: Path
    level: int = 1
    authors: tuple[Candidate, ...] = ()  # for a review: who wrote the change
    logs: Path | None = None  # a new folder for this run


@dataclass(frozen=True)
class Done:
    agent: Candidate
    reply: Reply
    logs: Path
    seconds: float = 0
    prompt: int = 0  # characters that afk gave it; what it read by itself comes on top


@dataclass
class Crew:
    project: Project
    machine: Machine
    env: Mapping[str, str]
    clock: Callable[[], float] = time.time
    state: Path = field(init=False)
    meter: Meter = field(init=False)

    def __post_init__(self) -> None:
        self.state = state_folder(self.env)
        self.meter = Meter(self.state / "usage", self.env, self.clock)

    def fit(
        self, role: Role, level: int = 1, authors: Collection[Candidate] = ()
    ) -> list[Candidate]:
        pool = able(self.project.roles.get(role, ()), level)
        if role in COMMANDS:
            pool = [c for c in pool if tool_of(self.provider(c)).can_write]
        return reviewers(pool, authors) if authors else pool

    def provider(self, agent: Candidate) -> Provider:
        return self.machine.provider(agent.provider)

    def readings(self, agents: Collection[Candidate]) -> dict[str, Reading]:
        """By the providers' names. Asks them all at the same time."""
        providers = {a.provider: self.provider(a) for a in agents}
        with ThreadPoolExecutor(max_workers=max(1, len(providers))) as threads:
            return dict(
                zip(providers, threads.map(self.meter.read, providers.values()), strict=True)
            )

    def offers(self, agents: Collection[Candidate]) -> dict[str, Offer]:
        readings, now = self.readings(agents), self.clock()
        return {a.name: readings[a.provider].offer(self.provider(a), a.model, now) for a in agents}

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        """Runs the agent with the most to spare. Nobody: the message says what each waits for."""
        agents = self.fit(task.role, task.level, task.authors)
        if not agents:
            raise Nobody(self._why_nobody(task))
        if going := self._going(task, agents):
            picked()
            return self._go_on(*going, task)
        offers = self.offers(agents)
        why = {n: o.blocked for n, o in offers.items() if o.blocked}
        for agent in ranked(agents, offers):
            provider = self.provider(agent)
            with slot_file(self.state / "slots", provider.name, provider.slots) as held:
                if held is None:
                    why[agent.name] = "all slots are taken"
                    continue
                job = self._job(agent, task)
                if through := self._gaps_of(provider, job):
                    why[agent.name] = "its box is not closed, see afk doctor: " + ", ".join(through)
                    continue
                picked()  # it has its place, so whoever comes next may look for one
                return self._run(agent, provider, job, None if held == NO_LIMIT else held)
        raise Nobody("; ".join(f"{name}: {reason}" for name, reason in why.items()))

    def _why_nobody(self, task: Task) -> str:
        if not self.project.roles.get(task.role):
            return f"no agent has the role {task.role}"
        if task.authors:
            return "no agent has the role reviewer"
        return f"no agent with the role {task.role} has level {task.level}"

    def _job(self, agent: Candidate, task: Task) -> Job:
        moment = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
        name = f"{moment}-{task.role}-{uuid.uuid4().hex[:6]}"
        logs = task.logs or self.state / "runs" / name
        folder, writes = task.folder.resolve(), task.role in COMMANDS
        private = (*self.machine.private(), str(self.state), str(machine_file(self.env).parent))
        prompt = task.prompt
        if note := self.project.notes.get(task.role):
            prompt = f"{prompt}\n\nThe owner's rules for you in this project:\n{note}"
        return Job(prompt, agent.model, folder, logs, agent.effort, writes, private)

    def _going(self, task: Task, agents: Collection[Candidate]) -> tuple[Candidate, float] | None:
        """Who does this already since before afk restarted, and the time of the start.

        Whoever may not do it any more is ended.
        """
        if not task.logs or not goes_on(task.logs):
            return None
        try:
            found = json.loads((task.logs / AGENT).read_text(encoding="utf-8"))
            agent, begun = Candidate(**found["agent"]), float(found["begun"])
        except (OSError, ValueError, TypeError, KeyError):
            agent, begun = None, 0.0
        if agent in agents and agent:
            return agent, begun
        end_left_over(task.logs)
        return None

    def _go_on(self, agent: Candidate, begun: float, task: Task) -> Done:
        provider, job = self.provider(agent), self._job(agent, task)
        used_up, since = self.meter.watch(provider, agent.model), max(0.0, self.clock() - begun)
        reply = go_on(tool_of(provider), job, since, used_up)
        return self._done(agent, provider, job, reply, begun)

    def _run(self, agent: Candidate, provider: Provider, job: Job, slot: int | None) -> Done:
        used_up = self.meter.watch(provider, agent.model)
        job.logs.mkdir(parents=True, exist_ok=True)
        begun = self.clock()
        about = {"agent": vars(agent), "begun": begun}
        (job.logs / AGENT).write_text(json.dumps(about), encoding="utf-8")
        reply = run(tool_of(provider), provider, job, self.env, used_up, slot)
        return self._done(agent, provider, job, reply, begun)

    def _done(
        self, agent: Candidate, provider: Provider, job: Job, reply: Reply, begun: float
    ) -> Done:
        if reply.outcome is Outcome.LIMIT and not provider.url and not reply.by_afk:
            self.meter.limit_met(provider, reply.resets_at, agent.model)
        return Done(agent, reply, job.logs, self.clock() - begun, len(job.prompt))

    def _gaps_of(self, provider: Provider, job: Job) -> dict[Gap, list[str]]:
        """Tried before every start, because an update of a tool can open its box."""
        try:
            found = gaps(tool_of(provider), provider, job, self.env)
        except (ToolError, ConfigError) as error:
            return {gap: [str(error)] for gap in Gap}
        return {gap: what for gap, what in found.items() if gap not in self.machine.accepted_gaps}

    def open_boxes(self, folder: Path) -> list[str]:
        """What the agents of each role could get at beyond the accepted gaps."""
        found = []
        for role, pool in self.project.roles.items():
            for agent in pool:
                task = Task(role, "", folder)
                for gap, what in self._gaps_of(
                    self.provider(agent), self._job(agent, task)
                ).items():
                    found.append(f"{agent.name} as {role}: {gap} is open: {', '.join(what[:3])}")
        return found

    # ------------------------------------------------------------------------- checks

    def problems(self) -> list[str]:
        """Everything that would keep an agent from working, without starting one."""
        agents = list(self.project.agents.values())
        providers = {a.provider: self.provider(a) for a in agents}
        with ThreadPoolExecutor(max_workers=max(1, len(providers))) as threads:
            offered = dict(
                zip(providers, threads.map(self._offered, providers.values()), strict=True)
            )
        found = [f"{name}: {got}" for name, got in offered.items() if isinstance(got, str)]
        for agent in agents:
            models = offered[agent.provider]
            if not isinstance(models, str):
                found += self._wrong_model(agent, models)
        used = {a.name for pool in self.project.roles.values() for a in pool}
        found += [f"{a.name} has no role" for a in agents if a.name not in used]
        for role in sorted(COMMANDS):
            found += [
                f"{a.name}: {a.provider} may not write code, so it cannot be a {role}"
                for a in self.project.roles.get(role, ())
                if not isinstance(offered[a.provider], str)
                and not tool_of(self.provider(a)).can_write
            ]
        if wrong := self.machine.accepted_gaps - set(Gap):
            found.append(f"accepted_gaps: there is no {', '.join(sorted(wrong))}")
        return found + self._gaps()

    def _offered(self, provider: Provider) -> dict[str, tuple[str, ...]] | str:
        try:
            tool = tool_of(provider)
            env = environment(tool, provider, self.env)
            program(tool, env)
            if provider.url:
                return {name: model.efforts for name, model in served(provider).items()}
            models = tool.models(env)
        except (ToolError, ConfigError) as error:
            return str(error)
        unknown = self.meter.read(provider).unknown
        return f"its usage cannot be read: {unknown}" if unknown else models

    def _wrong_model(self, agent: Candidate, models: Mapping[str, Sequence[str]]) -> list[str]:
        name = f"{agent.name}: {agent.provider}"
        if models and agent.model not in models:
            return [f"{name} does not offer {agent.model}; it has {', '.join(models)}"]
        efforts = models.get(agent.model) or tool_of(self.provider(agent)).efforts
        if agent.effort and agent.effort not in efforts:
            return [f"{name} knows no effort {agent.effort}; it has {', '.join(efforts)}"]
        return []

    def _gaps(self) -> list[str]:
        roles = self.project.roles
        waits = {
            Role.ANALYST: "nobody shapes tickets",
            Role.ARCHITECT: "changes that need one wait",
            Role.DEV: "nothing is built",
            Role.SENIOR_DEV: "a ticket that gets stuck gets no second try",
            Role.REVIEWER: "every change waits for a review",
            Role.QA: "proofs by QA wait",
        }
        found = [
            f"no agent has the role {r}: {what}" for r, what in waits.items() if not roles.get(r)
        ]
        pool = roles.get(Role.REVIEWER, ())
        for author in dict.fromkeys(a for r in sorted(WRITES) for a in roles.get(r, ())):
            fitting = reviewers(pool, [author])
            names = ", ".join(c.name for c in fitting)
            if pool and not independent(fitting[0], [author]):
                found.append(f"nobody is independent of {author.name}, so {names} would review it")
            elif pool and fitting[0].level == author.level:
                found.append(f"no stronger agent reviews {author.name}, only {names} of its level")
        return found
