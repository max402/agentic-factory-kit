"""Who may review whom: the reviewer is stronger than the author."""

from collections.abc import Collection, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Candidate:
    """One entry of a role's pool. The pool's order is the owner's order of preference."""

    name: str
    level: int
    effort: str = ""


def reviewers(pool: Iterable[Candidate], author_levels: Collection[int]) -> list[Candidate]:
    """Who of the pool may review the change, in the pool's order. Empty when nobody may.

    `author_levels` are the levels of everybody who wrote a part of it, a senior included.
    """
    if not author_levels:
        raise ValueError("a change has at least one author")
    strongest = max(author_levels)
    return [c for c in pool if c.level > strongest]
