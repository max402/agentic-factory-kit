import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from afk.config.machine import Machine, Provider
from afk.config.project import Project
from afk.domain.lifecycle import Role
from afk.domain.staffing import Candidate
from afk.engine.crew import Crew, Nobody, Task
from afk.machine.processes import end_left_over, ended_with, goes_on
from afk.machine.slots import slot
from afk.providers import box as boxes
from afk.providers import tool as tools
from afk.providers.box import Gap
from afk.providers.tool import Outcome, Reply
from tests.fakes import install

DAY = 86400
NOW = 1_798_000_000.0
A = Candidate("a", "big", 3, "low", "claude")
B = Candidate("b", "big", 3, "low", "codex")
C = Candidate("c", "big", 4, "low", "grok")
DONE = [{"type": "result", "is_error": False, "result": "done"}]
TURN = [{"type": "turn.completed"}]
Make = Callable[..., Crew]


class World:
    """Three plans, a clock, and nothing real."""

    def __init__(self, folder: Path) -> None:
        self.bin, self.now = folder / "bin", NOW
        self.work = folder / "work"
        (self.work / ".git").mkdir(parents=True)
        self.env = {
            "HOME": str(folder / "home"),
            "PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin",
        }
        (folder / "home").mkdir()
        self.claude(50)
        self.codex(50)
        self.grok(50)

    def claude(self, used: int, events: object = DONE) -> None:
        page = json.dumps({"result": f"Current week: {used}% used"})
        install(self.bin, "claude", {"asks": {"/usage": page}, "events": events})

    def codex(self, used: int | None) -> None:
        week = {"usedPercent": used, "windowDurationMins": 7 * 1440, "resetsAt": NOW + 7 * DAY}
        limits = {"rateLimits": {"primary": week}} if used is not None else {}
        server = {"account/rateLimits/read": limits}
        install(self.bin, "codex", {"server": server, "events": TURN})

    def grok(self, used: int | None) -> None:
        usage = json.dumps({"period": "weekly", "usedPercent": used})
        asks = {"usage": usage, "models": "  * big\n"}
        install(self.bin, "grok", {"asks": asks, "events": DONE})

    def crew(self, roles: dict[Role, tuple[Candidate, ...]], **machine: object) -> Crew:
        agents = {c.name: c for pool in roles.values() for c in pool}
        project = Project("SHOP", agents=agents, roles=roles)
        settings = {"accepted_gaps": frozenset(Gap)} | machine
        return Crew(project, Machine(**settings), self.env, lambda: self.now)  # type: ignore[arg-type]

    def task(self, role: Role = Role.DEV, level: int = 1, *authors: Candidate) -> Task:
        return Task(role, "Hi", self.work, level, authors)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setattr(tools, "PLACES", ())
    monkeypatch.setattr(boxes, "HOSTS", ())
    return World(tmp_path)


def test_the_plan_with_the_most_left_is_used(world: World) -> None:
    crew = world.crew({Role.DEV: (A, B)})
    assert crew.start(world.task()).agent == A
    world.claude(80)
    world.now += 60
    assert crew.start(world.task()).agent == B


def test_an_unknown_usage_could_cost_money_so_nothing_starts(world: World) -> None:
    world.codex(None)
    crew = world.crew({Role.DEV: (B, A)})
    assert crew.start(world.task()).agent == A
    world.claude(100)
    world.now += 60
    with pytest.raises(Nobody, match=r"b: usage unknown, and it could cost money.*a: weekly limit"):
        crew.start(world.task())


def test_a_plan_is_used_to_its_end(world: World) -> None:
    world.claude(99)
    assert world.crew({Role.DEV: (A,)}).start(world.task()).agent == A


def test_a_run_ends_with_the_plan(world: World) -> None:
    used_up = world.crew({}).meter.watch(Provider("codex", "codex"), "big")
    said = []
    for used in (99, None, None, 99, None, None, None, 100):
        world.codex(used)
        world.now += 60
        said.append(used_up())
    assert said[:6] == [""] * 6
    assert "usage unknown" in said[6]
    assert said[7] == "weekly limit: 100 % used"


def test_the_reserve_can_be_set(world: World) -> None:
    kept = {"claude": Provider("claude", "claude", keep_free=50)}
    with pytest.raises(Nobody, match="a: weekly limit: 50 % used, 50 % kept"):
        world.crew({Role.DEV: (A,)}, providers=kept).start(world.task())


def test_a_limit_pauses_the_plan_until_its_reset(world: World) -> None:
    limit = {"status": "rejected", "resetsAt": NOW + 7200}
    met = [
        {"type": "rate_limit_event", "rate_limit_info": limit},
        {"type": "result", "is_error": True, "result": "no"},
    ]
    world.claude(10, met)
    crew = world.crew({Role.DEV: (A, B)})
    assert crew.start(world.task()).reply.outcome is Outcome.LIMIT
    world.claude(10)
    world.now += 3600
    assert crew.start(world.task()).agent == B
    world.now += 3601
    assert crew.start(world.task()).agent == A


def test_a_pause_ends_early_only_after_the_usage_was_seen_full(world: World) -> None:
    crew = world.crew({Role.DEV: (A,)})
    crew.meter.limit_met(Provider("claude", "claude"), NOW + 5 * DAY)
    offers = []
    for used in (10, 100, 10):
        world.claude(used)
        world.now += 60
        offers.append(not crew.offers([A])["a"].blocked)
    assert offers == [False, False, True]


def test_the_limit_of_one_model_leaves_the_others_free(world: World) -> None:
    crew = world.crew({Role.DEV: (A,)})
    small, plan = replace(A, name="s", model="small"), Provider("claude", "claude")

    def used(common: int, big: int) -> None:
        page = f"Current week (all models): {common}% used\nCurrent week (Big): {big}% used"
        install(world.bin, "claude", {"asks": {"/usage": json.dumps({"result": page})}})
        world.now += 60

    def blocked_after(common: int) -> list[bool]:
        used(common, 100)
        crew.meter.limit_met(plan, world.now + 7200, "big")
        used(40, 10)  # the page has room again, but the service has just refused
        return [bool(o.blocked) for o in crew.offers([A, small]).values()]

    assert blocked_after(40) == [True, False]
    world.now += DAY
    assert blocked_after(100) == [True, True]


def test_a_run_that_afk_stops_because_it_cannot_read_the_usage_pauses_nobody(world: World) -> None:
    crew, job = world.crew({Role.DEV: (A,)}), world.task()
    stopped = Reply(Outcome.LIMIT, "", "stopped: usage unknown", by_afk=True)
    crew._done(A, crew.provider(A), crew._job(A, job), stopped, NOW)  # noqa: SLF001
    assert not crew.offers([A])["a"].blocked


def test_slots_limit_an_own_server_and_not_a_plan(world: World) -> None:
    crew = world.crew({Role.DEV: (A,)}, providers={"claude": Provider("claude", "claude", slots=1)})
    with slot(crew.state / "slots", "claude", 1) as held:
        assert held
        with pytest.raises(Nobody, match="all slots are taken"):
            crew.start(world.task())
    assert crew.start(world.task()).agent == A


def test_an_open_box_stops_the_start(world: World) -> None:
    (Path(world.env["HOME"]) / ".codex").mkdir()  # the fake tool has no sandbox of its own
    crew = world.crew({Role.DEV: (B,), Role.ANALYST: (C,)}, accepted_gaps=frozenset())
    with pytest.raises(Nobody, match="b: its box is not closed, see afk doctor: files, write"):
        crew.start(world.task())
    with pytest.raises(Nobody, match="c: its box is not closed, see afk doctor: files"):
        crew.start(world.task(Role.ANALYST))
    assert "b as dev: files is open: " in crew.open_boxes(world.work)[0]


def test_a_tool_that_cannot_be_held_never_writes(world: World) -> None:
    crew = world.crew({Role.DEV: (C,)})
    with pytest.raises(Nobody):
        crew.start(world.task())
    assert "c: grok may not write code, so it cannot be a dev" in crew.problems()


def test_who_reviews_whom(world: World) -> None:
    crew = world.crew({Role.REVIEWER: (A, C)})
    small = Candidate("small", "s", 1)
    assert crew.fit(Role.REVIEWER, 1, [small]) == [A, C]
    assert crew.start(world.task(Role.REVIEWER, 1, B)).agent == C
    assert crew.start(world.task(Role.REVIEWER, 1, C)).agent == C
    with pytest.raises(Nobody, match="no agent has the role reviewer"):
        world.crew({}).start(world.task(Role.REVIEWER, 1, C))


def test_nobody_has_a_reason(world: World) -> None:
    crew = world.crew({Role.DEV: (A,)})
    with pytest.raises(Nobody, match="has level 4"):
        crew.start(world.task(level=4))
    with pytest.raises(Nobody, match="no agent has the role qa"):
        crew.start(world.task(Role.QA))


def test_problems_are_found_without_a_run(world: World) -> None:
    wrong = Candidate("wrong", "small", 2, "low", "grok")
    odd = Candidate("odd", "big", 2, "huge", "claude")
    lost = Candidate("lost", "big", 2, "", "attic")
    crew = world.crew(
        {Role.DEV: (odd, A), Role.QA: (wrong, lost), Role.REVIEWER: (odd, B)},
        accepted_gaps=frozenset({"fils"}),
    )
    found = "\n".join(crew.problems())
    for part in (
        "attic: attic: unknown tool attic",
        "wrong: grok does not offer small; it has big",
        "odd: claude knows no effort huge",
        "accepted_gaps: there is no fils",
        "no agent has the role senior_dev: a ticket that gets stuck gets no second try",
        "nobody is independent of a",
    ):
        assert part in found


STARTER = """
import json, sys
from pathlib import Path
from afk.config.machine import Machine, Provider
from afk.config.project import Project
from afk.domain.lifecycle import Role
from afk.domain.staffing import Candidate
from afk.engine.crew import Crew, Task
from afk.providers import box, tool
from afk.providers.box import Gap
tool.PLACES = box.HOSTS = ()
env, work, logs = json.loads(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
a = Candidate("a", "big", 3, "low", "claude")
roles = {Role.DEV: (a,)}
machine = Machine({"claude": Provider("claude", "claude", slots=1)}, accepted_gaps=frozenset(Gap))
Crew(Project("SHOP", agents={"a": a}, roles=roles), machine, env).start(
    Task(Role.DEV, "Hi", work, logs=logs))
"""


@pytest.fixture
def left(world: World, tmp_path: Path) -> Iterator[Path]:
    """An agent whose afk was killed in the middle."""
    page = json.dumps({"result": "Current week: 1% used"})
    slow = {"asks": {"/usage": page}, "events": DONE, "sleep": 3}
    install(world.bin, "claude", slow)
    logs = tmp_path / "run"
    command = [sys.executable, "-c", STARTER, json.dumps(world.env), str(world.work), str(logs)]
    with subprocess.Popen(command) as afk:
        for _ in range(100):
            if goes_on(logs) and b"seen" in (logs / "events.jsonl").read_bytes():
                break
            time.sleep(0.1)
        afk.kill()
    install(world.bin, "claude", slow | {"events": []})  # a second start would bring nothing
    assert goes_on(logs)
    yield logs
    end_left_over(logs)


@pytest.mark.parametrize("down", [0, 4])
def test_an_agent_goes_on_when_afk_dies(world: World, left: Path, down: int) -> None:
    time.sleep(down)  # it may end while no afk is there
    held = Provider("claude", "claude", slots=1)
    crew = world.crew({Role.DEV: (A,)}, providers={"claude": held})
    crew.clock = time.time
    if not down:  # it still holds its slot, so no second one starts
        with pytest.raises(Nobody, match="all slots are taken"):
            crew.start(world.task())
    done = crew.start(replace(world.task(), logs=left))
    assert (done.agent, done.reply.outcome, done.reply.text) == (A, Outcome.OK, "done")
    assert (left / "events.jsonl").read_text(encoding="utf-8").count('"type": "seen"') == 1
    assert crew.start(replace(world.task(), logs=left)).reply.text == "done"  # read once more
    with slot(crew.state / "slots", "claude", 1) as free:
        assert free


def test_an_agent_that_lost_its_role_is_ended(world: World, left: Path) -> None:
    done = world.crew({Role.DEV: (B,)}).start(replace(world.task(), logs=left))
    assert done.agent == B
    assert '"seen"' in (left / "events.jsonl").read_text(encoding="utf-8")
    assert not goes_on(left) or ended_with(left) == 0
