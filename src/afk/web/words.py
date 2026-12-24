"""Plain words for what the board writes in short."""

from datetime import datetime, timedelta

from afk.domain.lifecycle import State

STATES = {
    State.IDEA: "An idea",
    State.SHAPING: "Being described",
    State.READY: "Ready to be built",
    State.BUILDING: "Being built",
    State.CHECKING: "Being checked",
    State.REVIEWING: "In review",
    State.REPAIRING: "Being repaired",
    State.MERGING: "Being merged",
    State.VERIFYING: "Merged, last proofs",
    State.DONE: "Finished",
    State.PARKED: "Put aside",
    State.CANCELLED: "Dropped",
    State.DUPLICATE: "Covered by another ticket",
}
ACTIONS = {
    "shape": "Describes it",
    "build": "Builds it",
    "repair": "Repairs it",
    "senior_attempt": "Repairs it, as the senior",
    "review": "Reviews it",
    "architect_review": "Reviews it, as the architect",
    "decide": "Decides an open question",
    "run_qa": "Tries it out",
    "wait": "Waits for its checks",
    "merge": "Merges it",
    "verify": "Looks at it after the merge",
}
ROLES = {
    "analyst": "analyst",
    "architect": "architect",
    "dev": "developer",
    "senior_dev": "senior developer",
    "reviewer": "reviewer",
    "qa": "tester",
}
DECISIONS = {
    "waiting": "Waits for you",
    "accepted": "Decided by afk",
    "changed": "Changed by you",
    "approved": "Approved by you",
}


def count(number: int, one: str, many: str = "") -> str:
    return f"{number} {one if number == 1 else many or f'{one}s'}"


def day(moment: float, now: float) -> str:
    then, today = _local(moment), _local(now).date()
    near = {0: "today", -1: "yesterday", 1: "tomorrow"}
    return near.get((then.date() - today).days) or f"{then:%A} {then.day} {then:%B}"


def when(moment: float, now: float) -> str:
    return f"{day(moment, now)} {_local(moment):%H:%M}"


def lasted(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "less than a minute"
    if minutes < 120:
        return f"{minutes} min"
    return f"{timedelta(minutes=minutes) / timedelta(hours=1):.0f} hours"


def amount(tokens: float) -> str:
    for size, name in ((1e9, "billion"), (1e6, "million"), (1e3, "thousand")):
        if tokens >= size:
            return f"{tokens / size:.1f} {name}"
    return f"{tokens:.0f}"


def _local(moment: float) -> datetime:
    return datetime.fromtimestamp(moment).astimezone()
