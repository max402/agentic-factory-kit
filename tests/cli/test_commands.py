import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from afk.board.form import to_data
from afk.cli.main import main
from afk.config.machine import Machine
from afk.domain.history import Ci
from afk.engine import checks
from afk.engine.checks import run_checks
from afk.providers.box import Box
from tests.cli.test_agents import CONFIG, shop
from tests.engine.test_loop import ticket as made

__all__ = ["shop"]
Say = Callable[..., tuple[int, str, str]]


@pytest.fixture
def afk(shop: Path, capsys: pytest.CaptureFixture[str]) -> Say:
    (shop / ".afk").mkdir()
    (shop / ".afk/config.toml").write_text(CONFIG, encoding="utf-8")

    def call(*args: str) -> tuple[int, str, str]:
        code = main(["--project", str(shop), *args])
        out, err = capsys.readouterr()
        return code, out, err

    return call


def add(afk: Say, folder: Path, state: str = "ready") -> None:
    fixed = {"number", "state", "blocked_by", "part_of", "discovered_from"}
    data = {k: v for k, v in to_data(made(1)).items() if k not in fixed}
    file = folder / "ticket.json"
    file.write_text(json.dumps(data), encoding="utf-8")
    assert afk("ticket", "new", "--file", str(file))[0] == 0
    for step in ("shaping", state):
        assert afk("ticket", "edit", "1", "--state", step)[0] == 0


def test_it_refuses_to_work_where_it_could_push_to_somebody(afk: Say, shop: Path) -> None:
    code, _, error = afk("run")
    assert code == 1
    assert "no way to GitHub" in error
    git = ["git", "-C", str(shop), "remote", "add", "origin", "git@github.com:someone/shop.git"]
    subprocess.run(git, check=True)
    assert "no way to GitHub" in afk("run")[2]


def test_watching_starts_and_changes_nothing(afk: Say, tmp_path: Path) -> None:
    add(afk, tmp_path)
    before = afk("ticket", "show", "1", "--json")[1]
    code, out, _ = afk("watch")
    assert code == 0
    assert "Would start now" in out
    assert "build by a" in out
    assert afk("ticket", "show", "1", "--json")[1] == before


def test_status_pause_and_stop(afk: Say, tmp_path: Path) -> None:
    add(afk, tmp_path)
    afk("pause")
    out = afk("status")[1]
    assert "does not run" in out
    assert "paused" in out
    assert "nothing is built yet" in out
    afk("resume")
    assert "paused" not in afk("status")[1]
    assert "does not run" in afk("stop")[1]


def test_report_and_session(afk: Say, shop: Path) -> None:
    assert afk("report")[1].startswith("Nothing new.")
    afk("report", "--told", "3")
    assert "afk approve N" in (text := afk("session")[1])
    assert str(shop) in text
    assert afk("approve", "1")[0] == 1


def test_the_first_talk_leads_to_a_brief(afk: Say, shop: Path) -> None:
    assert "no product brief" in afk("report")[1]
    assert "afk brief --file -" in afk("session", "--first")[1]
    file = shop / "brief.md"
    file.write_text("A shop for books.\n", encoding="utf-8")
    afk("brief", "--file", str(file))
    assert afk("brief")[1] == "A shop for books.\n"
    assert "no product brief" not in afk("report")[1]


def test_a_task_starts_the_session_wherever_it_runs(afk: Say, shop: Path) -> None:
    text = afk("session", "--task")[1]
    assert f"--project {shop} session" in text
    assert "{" not in text


def test_the_coordinator_is_a_tool_of_the_owner(
    afk: Say, shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = tmp_path / "tools/codex"
    program.parent.mkdir()
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent))
    monkeypatch.chdir(shop)
    started: list[list[str]] = []
    monkeypatch.setattr(os, "execv", lambda _, command: started.append(command))
    afk("coordinator", "codex")  # nothing is on the board yet
    afk("brief", "--file", str(_brief_file(tmp_path)))
    afk("coordinator", "codex")
    assert [c[0] for c in started] == [str(program)] * 2
    assert "first talk" in " ".join(started[0][1].split())
    assert "afk report" in started[1][1]


def _brief_file(folder: Path) -> Path:
    file = folder / "brief.md"
    file.write_text("A shop.", encoding="utf-8")
    return file


def test_checks_stop_at_the_first_that_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checks, "SANDBOX", Path("/bin/sh"))
    monkeypatch.setattr(Box, "wrap", lambda _, command: list(command))
    env = {"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}
    commands = ("echo one", "echo two; exit 3", "echo three")
    got = run_checks(Machine(), env, commands, 1, tmp_path, tmp_path / "logs")
    assert got.ci is Ci.FAILED
    assert "two" in got.output
    assert "ended with 3" in got.output
    assert "three" not in got.output
    slow = run_checks(Machine(), env, ("sleep 5",), 0.01, tmp_path, tmp_path / "l2")
    assert "took too long" in slow.output
    assert run_checks(Machine(), env, ("true",), 1, tmp_path, tmp_path / "l3").ci is Ci.GREEN


def test_the_skills_lead_to_the_commands(afk: Say, tmp_path: Path) -> None:
    assert afk("skills", str(tmp_path / "skills"))[0] == 0
    text = (tmp_path / "skills/afk-daily/SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: afk-daily\n")
    assert "afk session" in text
