"""This repository is public. Private names are kept in a file that is never committed."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
NAMES = ROOT / "private-names.txt"


@pytest.mark.skipif(not NAMES.exists(), reason="no private-names.txt on this machine")
def test_no_private_name_is_in_the_repository() -> None:
    names = [n.strip().lower() for n in NAMES.read_text(encoding="utf-8").splitlines()]
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    for file in filter(None, listed.split("\0")):
        path = ROOT / file
        text = file + "\n" + (path.read_text(encoding="utf-8") if path.is_file() else "")
        assert not [n for n in names if n and n in text.lower()], f"{file} has a private name"
