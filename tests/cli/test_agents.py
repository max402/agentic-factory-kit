import json
import os
import subprocess
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from afk.cli.main import main
from afk.config.machine import load_machine
from afk.config.project import load, parse
from afk.domain.lifecycle import Role
from afk.forge.github import repo_of
from afk.providers import box as boxes
from afk.providers import tool as tools
from afk.providers.box import Gap
from tests.fakes import install, model_server

Run = Callable[..., tuple[int, str]]
CONFIG = """
[project]
key = "SHOP"

[roles]
dev = ["a"]
senior_dev = ["b"]
reviewer = ["b"]

[agents.a]
provider = "claude"
model = "small"
level = 1

[agents.b]
provider = "claude"
model = "big"
effort = "low"
level = 3
"""


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(tools, "PLACES", ())
    monkeypatch.setattr(boxes, "HOSTS", ())
    root = tmp_path / "shop"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    page = json.dumps({"result": "Current week: 40% used"})
    done = [{"type": "result", "is_error": False, "result": "well done"}]
    install(tmp_path / "bin", "claude", {"asks": {"/usage": page}, "events": done})
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    for name in ("CONFIG", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def afk(shop: Path, capsys: pytest.CaptureFixture[str]) -> Run:
    assert shop.is_dir()

    def run(*args: str) -> tuple[int, str]:
        code = main(args)
        got = capsys.readouterr()
        return code, got.out + got.err

    return run


def configure(shop: Path, gaps: tuple[str, ...] = tuple(Gap)) -> None:
    (shop / ".afk").mkdir(exist_ok=True)
    (shop / ".afk/config.toml").write_text(CONFIG, encoding="utf-8")
    machine = shop.parent / "config/afk/machine.toml"
    machine.parent.mkdir(parents=True, exist_ok=True)
    machine.write_text(f"accepted_gaps = {json.dumps(gaps)}\n", encoding="utf-8")


def test_the_team_and_its_room(shop: Path, afk: Run) -> None:
    configure(shop)
    code, said = afk("agents", "list")
    assert (code, "  a                level 1  room 0.6" in said) == (0, True)
    assert "claude: weekly 40 % used" in afk("usage")[1]
    assert json.loads(afk("agents", "list", "--json")[1])["roles"]["dev"] == ["a"]


def test_one_agent_tried(shop: Path, afk: Run) -> None:
    configure(shop)
    code, said = afk("agents", "try", "reviewer", "Look", "--author", "a")
    assert code == 0
    assert said.startswith("b: ok")
    assert said.endswith("well done\n")
    code, said = afk("agents", "try", "reviewer", "Look", "--author", "b")
    assert (code, "not independent of the author" in said) == (0, True)
    assert "there is no agent c" in afk("agents", "try", "reviewer", "Look", "--author", "c")[1]


def test_doctor_names_a_missing_tool(shop: Path, afk: Run) -> None:
    configure(shop)
    code, said = afk("doctor")
    assert (code, "no agent has the role qa" in said, "installed" in said) == (1, True, False)
    (shop.parent / "bin/claude").unlink()
    code, said = afk("doctor")
    assert (code, "claude is not installed" in said) == (1, True)


def test_a_heavy_command_keeps_its_result(afk: Run) -> None:
    assert afk("heavy", "--", "sh", "-c", "exit 4")[0] == 4


def answers(monkeypatch: pytest.MonkeyPatch, given: Iterator[str]) -> None:
    monkeypatch.setattr("builtins.input", lambda _="": next(given))


def test_init_guides_to_a_team(shop: Path, afk: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    models: list[dict[str, object]] = [{"id": "tiny", "reasoning": {"efforts": ["low"]}}]
    with model_server(models) as url:
        given = ["", "", url, "attic", "", "2", *[""] * 40]

        def answer(words: str = "") -> str:
            return "y" if words.startswith("\nWrite this") else given.pop(0)

        monkeypatch.setattr("builtins.input", answer)
        code, said = afk("init")
    assert (code, said.endswith("written\n")) == (0, True)
    project = load(shop)
    assert project.key == "SHOP"
    assert [c.model for c in project.roles[Role.DEV]] == ["tiny"]
    assert project.roles[Role.DEV][0].effort == "low"
    assert project.roles[Role.REVIEWER][0].level > project.roles[Role.DEV][0].level
    server = load_machine(shop.parent / "config/afk/machine.toml").provider("attic")
    assert (server.url, server.slots) == (url, 2)
    status = subprocess.run(["git", "status", "--porcelain"], capture_output=True, check=True)
    assert status.stdout == b""


def test_init_writes_nothing_without_a_yes(
    shop: Path, afk: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers(monkeypatch, iter([""] * 60))
    code, said = afk("init")
    assert (code, said.endswith("nothing was written\n")) == (1, True)
    assert not (shop / ".afk").exists()


def test_init_from_a_file_keeps_the_version_before(shop: Path, afk: Run) -> None:
    configure(shop)
    new = shop.parent / "new.toml"
    new.write_text(CONFIG.replace('"SHOP"', '"MART"'), encoding="utf-8")
    code, said = afk("init", "--from", str(new))
    assert (code, '+key = "MART"' in said) == (0, True)
    assert load(shop).key == "MART"
    before = (shop / ".afk/config.toml.before").read_text(encoding="utf-8")
    assert parse(tomllib.loads(before)).key == "SHOP"


@pytest.mark.parametrize(
    ("remote", "repo"),
    [
        ("git@github.com:someone/shop.git", "someone/shop"),
        ("https://github.com/someone/my.shop", "someone/my.shop"),
        ("https://example.com/someone/shop.git", ""),
        ("", ""),
    ],
)
def test_the_repository_is_read_from_the_checkout(shop: Path, remote: str, repo: str) -> None:
    if remote:
        subprocess.run(["git", "remote", "add", "origin", remote], check=True)
    assert repo_of(shop) == repo


def test_doctor_asks_for_the_two_apps(shop: Path, afk: Run) -> None:
    configure(shop)
    file = shop / ".afk/config.toml"
    file.write_text(CONFIG.replace('"SHOP"', '"SHOP"\nrepo = "a/shop"'), encoding="utf-8")
    assert "the two GitHub apps are missing in " in afk("doctor")[1]
