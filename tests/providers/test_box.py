"""The box is tried for real on macOS. Elsewhere the probe must say that there is none."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from afk.providers import box as boxes
from afk.providers.box import SANDBOX, Box, Gap, got_through, own_folder, probe, probe_command
from afk.providers.rehearsal import rehearse

ENV = {"PATH": "/usr/bin:/bin"}
only_macos = pytest.mark.skipif(not SANDBOX.exists(), reason="the box is a part of macOS")


@pytest.fixture
def made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Box:
    monkeypatch.setattr(boxes, "HOSTS", ())
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".netrc").write_text("made up", encoding="utf-8")
    logs = home / ".local/state/afk/runs/one"
    # A worktree: its .git is a file that leads into the main checkout.
    main = tmp_path / "main"
    (main / ".git/worktrees/work").mkdir(parents=True)
    (main / ".git/hooks").mkdir()
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / ".git").write_text(f"gitdir: {main}/.git/worktrees/work\n", encoding="utf-8")
    server = "http://127.0.0.1:9"
    (home / "keys").mkdir()
    private = ("~/keys",)
    return Box(home, folder, own_folder(logs), writes=True, server=server, private=private)


def shell(box: Box, command: str) -> bool:
    done = subprocess.run(
        box.wrap(["/bin/sh", "-c", command]),
        check=False,
        capture_output=True,
        env=ENV,
        cwd=box.folder,
    )
    return done.returncode == 0


@only_macos
def test_the_box_is_closed(made: Box) -> None:
    assert probe(made.wrap(probe_command(made, commands=True)), made, ENV) == {}


@only_macos
def test_what_the_box_allows_and_refuses(made: Box, tmp_path: Path) -> None:
    assert shell(made, "echo x > here && cat here")
    assert shell(made, f"echo x > {made.own}/settings/x && cat {made.own}/settings/x")
    assert not shell(made, f"echo x > {tmp_path}/outside")
    assert not shell(made, f"cat {made.home}/.netrc")
    assert not shell(made, f"ls {made.home}/keys")
    assert not shell(made, f"ls {made.home}/.local/state/afk/runs")
    assert not shell(made, f"echo x > {tmp_path}/main/.git/hooks/pre-commit")
    assert not shell(made, "echo x > .git")
    assert not shell(made, "/usr/bin/security help")


@only_macos
def test_a_link_does_not_lead_around_the_box(made: Box) -> None:
    assert not shell(made, f"ln -s {made.home}/.ssh link && ls link/")


@only_macos
def test_a_reading_role_writes_nothing(made: Box) -> None:
    reader = Box(made.home, made.folder, made.own)
    assert not shell(reader, "echo x > here")
    assert probe(reader.wrap(probe_command(reader, commands=False)), reader, ENV) == {}


def test_without_a_box_the_probe_finds_the_ways_out(made: Box) -> None:
    found = probe(probe_command(made, commands=True), made, ENV)
    assert found[Gap.FILES] == [str((made.home / p).resolve()) for p in (".ssh", ".netrc")] + [
        str((made.home / p).resolve()) for p in (".local/state/afk", "keys")
    ]
    assert str(made.home) in found[Gap.WRITE]
    assert not list(made.home.glob(".afk-probe*"))


def test_a_probe_that_does_not_run_proves_nothing(made: Box) -> None:
    assert set(probe(["/bin/sh", "-c", "exit 1"], made, ENV)) == set(Gap)
    assert set(probe(["/no/such/program"], made, ENV)) == set(Gap)


def test_a_server_elsewhere_opens_only_its_port(made: Box) -> None:
    away = Box(made.home, made.folder, made.own, server="http://10.1.2.3:8000").rules()
    assert '(remote ip "*:8000")' in away
    assert "*:" not in made.rules().replace("localhost:*", "")
    assert os.path.realpath(made.home / ".ssh") in away


# Asks twice, like the real tool, and runs the command that the server gives it.
CLIENT = """
import json, os, subprocess, urllib.request
def ask(messages):
    body = json.dumps({"messages": messages, "tools": [{"name": "Bash"}]}).encode()
    url = os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages"
    lines = urllib.request.urlopen(url, body).read().decode().splitlines()
    return [json.loads(line[6:]) for line in lines if line.startswith("data: ")]
delta = ask([{"role": "user", "content": "Go"}])[2]["delta"]
command = json.loads(delta["partial_json"])["command"]
said = subprocess.run(command, shell=True, capture_output=True, text=True).stdout
result = {"type": "tool_result", "content": [{"type": "text", "text": said}]}
assert ask([{"role": "user", "content": [result]}])[2]["delta"]["text"] == "done"
"""


def test_the_rehearsal_returns_what_the_command_printed(tmp_path: Path) -> None:
    client = [sys.executable, "-c", CLIENT]
    assert rehearse(client, "echo hello", ENV, tmp_path) == "hello\n"
    assert rehearse(["/bin/sh", "-c", "exit 0"], "echo hello", ENV, tmp_path) == ""
    assert rehearse(["/no/such/program"], "echo hello", ENV, tmp_path) == ""
    assert set(got_through("")) == set(Gap)
