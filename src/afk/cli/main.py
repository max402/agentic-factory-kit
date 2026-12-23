"""The `afk` command."""

import argparse
from collections.abc import Sequence
from importlib.metadata import version


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="afk", description="Continuous software development by AI agents"
    )
    parser.add_argument(
        "--version", action="version", version=f"afk {version('agentic-factory-kit')}"
    )
    parser.parse_args(argv)
    parser.print_help()
    return 0
