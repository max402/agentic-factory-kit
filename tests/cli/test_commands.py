import json
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from afk.board.form import to_data
from afk.cli.main import main
from afk.config.machine import Machine
from afk.config.project import Project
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


def test_checks_stop_at_the_first_that_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checks, "SANDBOX", Path("/bin/sh"))
    monkeypatch.setattr(Box, "wrap", lambda _, command: list(command))
    env = {"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}
    project = Project("SHOP", checks=("echo one", "echo two; exit 3", "echo three"))
    got = run_checks(project, Machine(), env, tmp_path, tmp_path / "logs")
    assert got.ci is Ci.FAILED
    assert "two" in got.output
    assert "ended with 3" in got.output
    assert "three" not in got.output
    slow = replace(project, checks=("sleep 5",), check_minutes=0.01)
    assert "took too long" in run_checks(slow, Machine(), env, tmp_path, tmp_path / "l2").output
    good = replace(project, checks=("true",))
    assert run_checks(good, Machine(), env, tmp_path, tmp_path / "l3").ci is Ci.GREEN
