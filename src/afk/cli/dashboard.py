"""The dashboard in the browser, read-only: `python -m afk.cli.dashboard`."""

import argparse
import secrets
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from afk.board.reading import read_only
from afk.board.store import Board
from afk.cli.work import loop_of
from afk.config.machine import load_machine, machine_file, state_folder
from afk.config.project import Places, Project, load
from afk.engine.around import Around, look_around
from afk.web.server import Server, Site

PORT = 7373


@dataclass(frozen=True)
class Seat:
    """What the loop is built from, with a board that cannot be written to."""

    project: Project
    board: Board
    args: argparse.Namespace

    def name(self, number: int) -> str:
        return f"{self.project.key}-{number}"

    def number(self, text: str) -> int:
        return int(text.rpartition("-")[2])

    def say(self, data: object, text: str) -> None:
        """There is nobody to say it to."""


def site_of(args: argparse.Namespace, secret: str = "") -> Site:
    path = Places.of(load(args.project).key).board

    @contextmanager
    def look() -> Iterator[tuple[Board, Around]]:
        project = load(args.project)  # again each time, because the owner may change it
        with read_only(path) as board:
            loop = loop_of(Seat(project, board, args))
            yield board, look_around(project, load_machine(machine_file()), state_folder(), loop)

    with look():  # a wrong setting should be told here and not in the browser
        pass
    return Site(look, path, secret)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser("afk dashboard", description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(), help="a folder in the project")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument(
        "--home-network", action="store_true", help="also for other devices, with a secret link"
    )
    args = parser.parse_args(argv)
    try:
        secret = secret_in(state_folder() / "dashboard.key") if args.home_network else ""
        server = Server(("" if secret else "127.0.0.1", args.port), site_of(args, secret))
    except (ValueError, OSError) as error:
        print(f"afk: {error}", file=sys.stderr)
        return 1
    for place, link in zip(("this machine", "other devices"), server.links(), strict=False):
        print(f"On {place}: {link}", flush=True)
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
    return 0


def secret_in(file: Path) -> str:
    """Stays the same, so that a bookmark goes on working."""
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch(mode=0o600)
        file.write_text(secrets.token_urlsafe(24), encoding="utf-8")
    return file.read_text(encoding="utf-8").strip()


if __name__ == "__main__":
    sys.exit(main())
