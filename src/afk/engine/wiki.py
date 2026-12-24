"""Pages of background knowledge that lie in the project's repository.

A page says in one of its first lines what it is about: `Files: src/shop/*, docs/prices.md`. An
agent gets only the pages for the files of its ticket.
"""

import fnmatch
import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path

from afk.domain.tickets import Ticket

MOST = 8000  # characters for one agent, about 2,000 tokens
FIRST_LINES = 10
_LINK = re.compile(r"\]\(([^)#\s]+)[^)]*\)")


@dataclass(frozen=True)
class Page:
    path: Path
    files: tuple[str, ...]
    text: str


def pages(folder: Path) -> list[Page]:
    found = []
    for path in sorted(folder.rglob("*.md")):
        if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
            continue
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        line = next(
            (x for x in text.splitlines()[:FIRST_LINES] if x.lower().startswith("files:")), ""
        )
        files = tuple(f.strip(" `") for f in line[len("files:") :].split(",") if f.strip(" `"))
        found.append(Page(path, files, text))
    return found


def pages_for(folder: Path, ticket: Ticket) -> list[Page]:
    """Those with the most matching files first, as many as fit. A page is never cut."""

    def fits(page: Page) -> int:
        return sum(any(fnmatch.fnmatch(f, p) for p in page.files) for f in ticket.files)

    chosen, room = list[Page](), MOST
    for page in sorted(pages(folder), key=fits, reverse=True):
        if fits(page) and len(page.text) <= room:
            chosen.append(page)
            room -= len(page.text)
    return chosen


def problems(folder: Path, known: Collection[str]) -> Iterator[tuple[Page, str]]:
    """What is wrong with the pages. `known` are the files of the project."""
    for page in pages(folder):
        if not page.files:
            yield page, "has no line `Files:`, so no agent ever gets it"
        for pattern in page.files:
            if not any(fnmatch.fnmatch(f, pattern) for f in known):
                yield page, f"is about {pattern}, and there is no such file any more"
        for link in _LINK.findall(page.text):
            outside = "://" in link or link.startswith("mailto:")
            if not outside and not (page.path.parent / link).exists():
                yield page, f"links to {link}, which is not there"
        if len(page.text) > MOST:
            yield page, f"has more than {MOST} characters, so no agent ever gets it"
