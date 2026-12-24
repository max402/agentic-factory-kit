"""The start at login. No test touches the real one of this machine."""

import plistlib
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from afk.machine.login import PROGRAM, AtLogin, LoginError


class Mac:
    """Answers like launchctl."""

    def __init__(self) -> None:
        self.loaded: set[str] = set()
        self.refuses = False

    def __call__(self, command: Sequence[str]) -> tuple[int, str]:
        _, what, where, *more = command
        label = where.rpartition("/")[2]
        if what == "print":
            return (0, "") if label in self.loaded else (113, "Could not find service")
        if what == "bootout":
            self.loaded.discard(label)
            return 0, ""
        assert what == "bootstrap"
        if self.refuses:
            return 5, "Bootstrap failed: 5: Input/output error"
        self.loaded.add(plistlib.loads(Path(more[0]).read_bytes())["Label"])
        return 0, ""


def start(folder: Path, mac: Mac, system: str = "darwin") -> AtLogin:
    env = {
        "HOME": str(folder), "PATH": f"/usr/bin:relative:/not/there:/bin:/usr/bin:{folder}",
        "SOME_API_KEY": "secret", "XDG_STATE_HOME": "/s",
    }  # fmt: skip
    return AtLogin("SHOP", folder / "a & b", folder / "state/loop.log", env, mac, system)


def test_what_it_tells_the_system(tmp_path: Path) -> None:
    made = start(tmp_path, Mac()).text()
    body = plistlib.loads(made.encode())
    assert body["ProgramArguments"][1:] == [*PROGRAM, "--project", f"{tmp_path}/a & b", "run"]
    assert Path(body["ProgramArguments"][0]).is_absolute()
    assert body["EnvironmentVariables"]["PATH"] == f"/usr/bin:/bin:{tmp_path}"
    assert body["EnvironmentVariables"]["XDG_STATE_HOME"] == "/s"
    assert "secret" not in made
    assert body["KeepAlive"] == {"SuccessfulExit": False}


@pytest.mark.skipif(not shutil.which("plutil"), reason="only on macOS")
def test_the_system_can_read_it(tmp_path: Path) -> None:
    file = tmp_path / "a.plist"
    file.write_text(start(tmp_path, Mac()).text(), encoding="utf-8")
    subprocess.run(["plutil", "-lint", str(file)], check=True)


def test_on_twice_and_off_twice(tmp_path: Path) -> None:
    mac = Mac()
    at_login = start(tmp_path, mac)
    assert not at_login.is_on()
    at_login.turn_on()
    at_login.turn_on()
    assert at_login.is_on()
    assert at_login.file == tmp_path / "Library/LaunchAgents/dev.afk.shop.plist"
    assert [at_login.turn_off(), at_login.turn_off()] == [True, False]
    assert not at_login.is_on()
    assert not at_login.file.exists()


def test_a_refusal_leaves_nothing_behind(tmp_path: Path) -> None:
    mac = Mac()
    mac.refuses = True
    with pytest.raises(LoginError, match="Input/output error"):
        start(tmp_path, mac).turn_on()
    assert not start(tmp_path, mac).file.exists()
    with pytest.raises(LoginError, match="only on macOS"):
        start(tmp_path, mac, "linux").turn_on()


def test_the_module_can_be_started() -> None:
    done = subprocess.run(
        [sys.executable, *PROGRAM, "--version"], check=True, capture_output=True, text=True
    )
    assert done.stdout.startswith("afk ")
