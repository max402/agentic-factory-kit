"""Stands between afk and one agent, so that afk may end or restart while the agent goes on.

It writes down how the agent ended, and holds the agent's slot as long as it lives. It is started as
a file of its own and uses nothing else of afk, so new code never changes it while it runs.
"""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path


def main(done: str, seconds: str, *command: str) -> None:
    # Everything but the three usual files is closed for the agent, the slot too.
    try:
        with subprocess.Popen(command) as process:
            try:
                code = process.wait(timeout=float(seconds))
            except subprocess.TimeoutExpired:  # afk is not there to stop it
                process.kill()
                code = process.wait()
    except OSError as error:
        sys.stderr.write(f"{error}\n")
        sys.stderr.flush()
        code = 127
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    os.killpg(0, signal.SIGTERM)  # what the agent has left behind
    time.sleep(0.2)
    new = Path(f"{done}.new")
    new.write_text(str(code), encoding="utf-8")
    new.replace(done)
    os.killpg(0, signal.SIGKILL)


def kept(command: Sequence[str], done: Path, seconds: float) -> list[str]:
    """The command that runs another one with a keeper."""
    return [sys.executable, "-I", "-S", __file__, str(done), str(seconds), *command]


if __name__ == "__main__":
    main(*sys.argv[1:])
