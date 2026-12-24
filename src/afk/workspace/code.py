"""The checkout that afk itself runs from."""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from afk.workspace.git import GitError


@dataclass(frozen=True)
class OwnCode:
    folder: Path
    base: str = "main"

    def head(self) -> str:
        return self._git("rev-parse", "HEAD")

    def why_not(self) -> str:
        """Why afk must not touch it. Empty: it may."""
        if (branch := self._git("rev-parse", "--abbrev-ref", "HEAD")) != self.base:
            return f"{self.folder} is on the branch {branch}, not on {self.base}"
        if self._git("status", "--porcelain", "--untracked-files=no"):
            return f"{self.folder} has changes that are not committed"
        return ""

    def newer(self) -> str:
        """The newest commit of the base branch, if it only adds to what is here."""
        self._git("fetch", "-q", "origin", f"+refs/heads/{self.base}:{self._remote}")
        new = self._git("rev-parse", self._remote)
        return new if new != self.head() and self._holds(new, self.head()) else ""

    def take(self, commit: str) -> None:
        self._git("merge", "-q", "--ff-only", commit)

    def go_back(self, commit: str) -> None:
        """Git refuses if that would lose a change that is not committed."""
        self._git("reset", "-q", "--keep", commit)

    @property
    def _remote(self) -> str:
        return f"refs/remotes/origin/{self.base}"

    def _holds(self, new: str, old: str) -> bool:
        return self._run("merge-base", "--is-ancestor", old, new).returncode == 0

    def _git(self, *command: str) -> str:
        done = self._run(*command)
        if done.returncode:
            raise GitError(f"git {command[0]}: {done.stderr.strip()[:300]}")
        return done.stdout.strip()

    def _run(self, *command: str) -> subprocess.CompletedProcess[str]:
        plain = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        return subprocess.run(
            ["git", *plain, *command],  # noqa: S607
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env | {"GIT_TERMINAL_PROMPT": "0"},
            cwd=self.folder,
        )
