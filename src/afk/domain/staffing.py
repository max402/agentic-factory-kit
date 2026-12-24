"""Who may review whom: the reviewer is stronger than the author."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Candidate:
    """One entry of a role's pool. The pool's order is the owner's order of preference."""

    name: str
    model: str
    level: int
    effort: str = ""


def reviewers(pool: Sequence[Candidate], authors: Collection[Candidate]) -> list[Candidate]:
    """Who of the pool may review the change, in the pool's order. Empty: the owner decides.

    `authors` are all who wrote a part of it, a senior included. When nobody in the pool is
    stronger, another model of the same level may do it.
    """
    if not authors:
        raise ValueError("a change has at least one author")
    strongest = max(a.level for a in authors)
    models = {a.model for a in authors}
    return [c for c in pool if c.level > strongest] or [
        c for c in pool if c.level == strongest and c.model not in models
    ]
