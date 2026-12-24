"""Tickets as plain data: what the database keeps and what `--json` shows and reads."""

from collections.abc import Callable, Mapping
from dataclasses import fields
from enum import Enum

from afk.domain.lifecycle import State
from afk.domain.tickets import (
    Criterion,
    Detail,
    Kind,
    Lane,
    Method,
    Priority,
    Proof,
    Size,
    Ticket,
)

LINKS = ("blocked_by", "part_of", "discovered_from")
# Not for an edit: links and states have rules of their own, a number never changes.
FIXED = {"number", "state", *LINKS}


class FormError(ValueError):
    pass


def to_data(ticket: Ticket) -> dict[str, object]:
    return {f.name: _plain(getattr(ticket, f.name)) for f in fields(ticket)}


def _plain(value: object) -> object:
    if isinstance(value, Priority | Size):
        return value.name
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, frozenset):
        return sorted(value)
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    if isinstance(value, Criterion | Detail | Proof):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)}
    return value


def from_data(data: Mapping[str, object]) -> dict[str, object]:
    """The fields of a ticket that `data` names, with their proper types."""
    unknown = [name for name in data if name not in _READERS]
    if unknown:
        raise FormError(f"unknown fields: {', '.join(unknown)}")
    out = {}
    for name, value in data.items():
        try:
            out[name] = _READERS[name](value)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise FormError(f"{name}: {value!r} does not fit") from error
    return out


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError
    return value


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise TypeError
    return value


def _number(value: object) -> int:
    if type(value) is not int:
        raise TypeError
    return value


def _items(value: object) -> list[object]:
    if not isinstance(value, list):
        raise TypeError
    return value


def _texts(value: object) -> tuple[str, ...]:
    return tuple(_text(v) for v in _items(value))


def _object(value: object, *names: str) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) - set(names):
        raise TypeError
    return value


def _criterion(value: object) -> Criterion:
    got = _object(value, "id", "text", "proof")
    proof = got.get("proof")
    return Criterion(_text(got["id"]), _text(got["text"]), None if proof is None else _proof(proof))


def _proof(value: object) -> Proof:
    got = _object(value, "method", "name")
    return Proof(Method(_text(got["method"])), _text(got.get("name", "")))


def _detail(value: object) -> Detail:
    got = _object(value, "title", "text")
    return Detail(_text(got["title"]), _text(got["text"]))


def _or_none[T](read: Callable[[object], T]) -> Callable[[object], T | None]:
    return lambda value: None if value is None else read(value)


_READERS: dict[str, Callable[[object], object]] = {
    "number": _number,
    "title": _text,
    "kind": lambda v: Kind(_text(v)),
    "state": lambda v: State(_text(v)),
    "story": _text,
    "tasks": _texts,
    "criteria": lambda v: tuple(_criterion(c) for c in _items(v)),
    "out_of_scope": _texts,
    "files": _texts,
    "open_questions": _texts,
    "details": lambda v: tuple(_detail(d) for d in _items(v)),
    "waiting": _text,
    "blocked_by": lambda v: frozenset(_number(n) for n in _items(v)),
    "part_of": _or_none(_number),
    "discovered_from": _or_none(_number),
    "lane": lambda v: Lane(_text(v)),
    "size": _or_none(lambda v: Size[_text(v)]),
    "level": _or_none(_number),
    "infrastructure": _flag,
    "priority": lambda v: Priority[_text(v)],
    "order": _or_none(_number),
}
