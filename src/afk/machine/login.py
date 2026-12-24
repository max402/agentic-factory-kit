"""Starts the loop when the owner logs in on a Mac, and again if it breaks down.

A LaunchAgent and no LaunchDaemon, because agents need the owner's desktop session: the keychain
that they sign in with, and a screen for tests of an app.
"""

import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

# -P: no file of the checkout may stand in for one of Python.
PROGRAM = ("-P", "-m", "afk.cli.main")
PAUSE = 60  # seconds between two starts, if it ends at once every time
# Where files are. Nothing else of the environment is kept, because it may hold secrets.
KEPT = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "GH_CONFIG_DIR")

# A command -> its exit code and what it printed.
type Ask = Callable[[Sequence[str]], tuple[int, str]]


class LoginError(RuntimeError):
    pass


def ask_system(command: Sequence[str]) -> tuple[int, str]:
    done = subprocess.run(command, check=False, capture_output=True, text=True, timeout=60)
    return done.returncode, (done.stdout + done.stderr).strip()


@dataclass(frozen=True)
class AtLogin:
    """The start of one project's loop at the login."""

    key: str
    checkout: Path
    log: Path
    env: Mapping[str, str]
    ask: Ask = ask_system
    system: str = sys.platform

    @property
    def label(self) -> str:
        return f"dev.afk.{self.key.lower()}"

    @property
    def file(self) -> Path:
        return Path(self.env["HOME"]) / "Library/LaunchAgents" / f"{self.label}.plist"

    @property
    def _place(self) -> str:
        return f"gui/{os.getuid()}"

    def text(self) -> str:
        folders = [f for f in self.env.get("PATH", "").split(":") if f.startswith("/")]
        path = ":".join(dict.fromkeys(f for f in folders if Path(f).is_dir()))
        command = [sys.executable, *PROGRAM, "--project", str(self.checkout), "run"]
        body = {
            "Label": self.label,
            "ProgramArguments": command,
            "WorkingDirectory": str(self.checkout),
            "EnvironmentVariables": {
                "PATH": path or "/usr/bin:/bin",
                "PYTHONUNBUFFERED": "1",
                **{name: self.env[name] for name in KEPT if self.env.get(name)},
            },
            "RunAtLoad": True,
            # `afk stop` ends well and lasts until the next login. Anything else starts it again.
            "KeepAlive": {"SuccessfulExit": False},
            "ThrottleInterval": PAUSE,
            "ExitTimeOut": 30,  # seconds to end the agents before it is killed
            "ProcessType": "Interactive",  # else the system slows it down
            "LimitLoadToSessionType": "Aqua",
            "StandardOutPath": str(self.log),
            "StandardErrorPath": str(self.log),
        }
        return plistlib.dumps(body, sort_keys=False).decode()

    def is_on(self) -> bool:
        return self.system == "darwin" and not self.ask([_CTL, "print", self._service()])[0]

    def turn_on(self) -> None:
        if self.system != "darwin":
            raise LoginError("afk can start by itself only on macOS so far")
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.file.parent.mkdir(parents=True, exist_ok=True)
        new = self.file.with_suffix(".new")
        new.write_text(self.text(), encoding="utf-8")
        shutil.move(new, self.file)
        if self.is_on():
            self._unload()
        code, said = self.ask([_CTL, "bootstrap", self._place, str(self.file)])
        if code:
            self.file.unlink()
            raise LoginError(
                f"macOS did not take it: {said}. You have to be logged in on the screen"
            )

    def turn_off(self) -> bool:
        """False: it was off already."""
        was = self.file.exists()
        if self.is_on():
            self._unload()
            was = True
        self.file.unlink(missing_ok=True)
        return was

    def _unload(self) -> None:
        code, said = self.ask([_CTL, "bootout", self._service()])
        if code:
            raise LoginError(f"macOS did not end it: {said}")

    def _service(self) -> str:
        return f"{self._place}/{self.label}"


_CTL = "/bin/launchctl"
