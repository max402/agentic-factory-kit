"""What happened to a ticket, as data for the board and back."""

from collections.abc import Callable, Mapping
from dataclasses import fields
from enum import Enum
from typing import Any

from afk.domain.history import (
    AfkDecided,
    ArchitectReviewed,
    BaseConflict,
    BranchMoved,
    Ci,
    Event,
    Grant,
    OwnerAnswered,
    QaRan,
    QaResult,
    Reviewed,
    Senior,
    SeniorMoved,
    Worked,
)
from afk.domain.review import Cause, Disposition, Verdict

_KINDS: dict[str, type] = {
    kind.__name__: kind
    for kind in (
        Worked, BranchMoved, BaseConflict, SeniorMoved, Reviewed, ArchitectReviewed, QaRan,
        OwnerAnswered, AfkDecided,
    )
}  # fmt: skip
_ENUMS: dict[str, Callable[[Any], object]] = {
    "to": Senior,
    "verdict": Verdict,
    "ci": Ci,
    "result": QaResult,
    "grant": Grant,
}


def event_to_data(event: Event) -> dict[str, object]:
    data: dict[str, object] = {"type": type(event).__name__}
    for field in fields(event):
        value = getattr(event, field.name)
        if field.name == "causes":
            value = [vars(c) | {"disposition": c.disposition.value} for c in value]
        data[field.name] = value.value if isinstance(value, Enum) else value
    return data


def event_from_data(data: Mapping[str, object]) -> Event:
    values = {k: _ENUMS[k](v) if k in _ENUMS else v for k, v in data.items() if k != "type"}
    if isinstance(causes := values.get("causes"), list):
        values["causes"] = tuple(
            Cause(**c | {"disposition": Disposition(c["disposition"])}) for c in causes
        )
    kind: Callable[..., Event] = _KINDS[str(data["type"])]
    return kind(**values)
