"""Who may do a step, who may review whom, and whose plan has the most left."""

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Candidate:
    """One entry of a role's pool. The pool's order is the owner's order of preference."""

    name: str
    model: str
    level: int
    effort: str = ""
    provider: str = ""  # whose plan or machine it uses


def reviewers(pool: Sequence[Candidate], authors: Collection[Candidate]) -> list[Candidate]:
    """Who of the pool may review the change, in the pool's order. Empty: the pool is.

    `authors` are all who wrote a part of it, a senior included. When nobody in the pool is
    stronger, another model of the same level may do it. If there is none either, the strongest of
    the pool do, and the report says so, see `independent`.
    """
    if not authors:
        raise ValueError("a change has at least one author")
    strongest = max(a.level for a in authors)
    top = max((c.level for c in pool), default=0)
    return (
        [c for c in pool if c.level > strongest]
        or [c for c in pool if independent(c, authors)]
        or [c for c in pool if c.level == top]
    )


def independent(reviewer: Candidate, authors: Collection[Candidate]) -> bool:
    """Stronger than every author, or another model of the same level."""
    strongest = max(a.level for a in authors)
    models = {a.model for a in authors}
    return reviewer.level > strongest or (
        reviewer.level == strongest and reviewer.model not in models
    )


def able(pool: Sequence[Candidate], level: int) -> list[Candidate]:
    return [c for c in pool if c.level >= level]


def for_level(
    devs: Sequence[Candidate], seniors: Sequence[Candidate], level: int
) -> tuple[bool, int]:
    """Who writes the code: whether a senior, and the level to ask for.

    If nobody has the level, the strongest there is tries it, because waiting helps nobody.
    """
    if able(devs, level):
        return False, level
    top = max((c.level for c in (*devs, *seniors)), default=1)
    return not able(devs, min(level, top)), min(level, top)


@dataclass(frozen=True)
class Window:
    """One limit of a plan, such as the one for a week."""

    name: str
    used: float  # percent
    resets_at: float | None = None  # seconds since 1970
    length: float | None = None  # seconds
    model: str = ""  # counts only for models with this in their name


@dataclass(frozen=True)
class Offer:
    """What a provider can give one candidate now."""

    spare: float = math.inf  # above 1: more is left than an even pace needs. inf: no limit
    blocked: str = ""  # why nothing may start


def offer(windows: Sequence[Window], model: str, now: float, keep_free: float) -> Offer:
    """The tightest window decides.

    What is left counts for more the sooner it is lost: half of a week's limit on its last day
    is plenty, half of it on the first day is not. `keep_free` percent stay with the owner.
    """
    spare = math.inf
    for window in windows:
        if window.model.lower() not in model.lower():
            continue
        if window.resets_at is not None and window.resets_at <= now:
            continue  # it has started again since the reading
        left = 100 - keep_free - window.used
        if left <= 0:
            kept = f", {keep_free:g} % kept" if keep_free else ""
            return Offer(0, f"{window.name} limit: {window.used:.0f} % used{kept}")
        time = 1.0
        if window.resets_at is not None and window.length:
            time = min(1.0, max(0.01, (window.resets_at - now) / window.length))
        spare = min(spare, left / (100 - keep_free) / time)
    return Offer(spare)


def ranked(pool: Sequence[Candidate], offers: Mapping[str, Offer]) -> list[Candidate]:
    """Who can start now, the one with the most to spare first, else in the pool's order.

    `offers` are by the candidates' names.
    """
    free = [c for c in pool if not offers[c.name].blocked]
    return sorted(free, key=lambda c: -offers[c.name].spare)
