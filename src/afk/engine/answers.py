"""Reads what agents answer. Each ends its answer with one JSON object of a fixed form."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from afk.domain.history import Grant
from afk.domain.review import Answer, Cause, Disposition, Status
from afk.domain.undo import Undo


class BadAnswerError(ValueError):
    """The answer has no usable result, so the run counts as one that came to nothing."""


@dataclass(frozen=True)
class Finding:
    cause: Cause
    text: str
    where: str = ""


@dataclass(frozen=True)
class Review:
    answers: tuple[Answer, ...]
    findings: tuple[Finding, ...]
    undo: Undo
    unclear: str = ""  # what is unclear in the ticket itself


@dataclass(frozen=True)
class Verdict:
    """What the architect says."""

    approved: bool
    findings: tuple[str, ...]
    undo: Undo


@dataclass(frozen=True)
class Choice:
    """What afk decides at a dead end. No grant: the ticket is dropped."""

    grant: Grant | None
    question: str
    why: str
    options: tuple[str, ...]
    answer: str


def last_object(text: str) -> dict[str, Any]:
    """The last JSON object in a text that may have words and other braces around it."""
    decoder, found, at = json.JSONDecoder(), None, 0
    while (at := text.find("{", at)) >= 0:
        try:
            value, at = decoder.raw_decode(text, at)
        except ValueError:
            at += 1
            continue
        if isinstance(value, dict):
            found = value
    if found is None:
        raise BadAnswerError("the answer has no JSON object")
    return found


def undo_of(text: str) -> Undo:
    """For who writes code. Silence is a doubt."""
    try:
        return _undo(last_object(text))
    except BadAnswerError:
        return Undo.UNSURE


def read_review(text: str) -> Review:
    data = last_object(text)
    try:
        answers = tuple(
            Answer(str(a["id"]), Status(a["status"]), str(a.get("evidence") or ""))
            for a in data["criteria"]
        )
        findings = tuple(_finding(f) for f in data.get("findings") or ())
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise BadAnswerError(f"the review does not have the form: {error!r}") from error
    return Review(answers, findings, _undo(data), str(data.get("ticket_unclear") or ""))


def _finding(data: Mapping[str, Any]) -> Finding:
    blocking = data["blocking"]
    if not isinstance(blocking, bool):
        raise TypeError("blocking")
    cause = Cause(str(data["cause"]), Disposition(data.get("state") or "open"), blocking)
    return Finding(cause, str(data["text"]), str(data.get("where") or ""))


def read_verdict(text: str) -> Verdict:
    data = last_object(text)
    if not isinstance(data.get("approved"), bool):
        raise BadAnswerError("the answer does not say whether it is approved")
    findings = tuple(str(f) for f in data.get("findings") or ())
    if not data["approved"] and not findings:
        raise BadAnswerError("not approved, but no reason is given")
    return Verdict(data["approved"], findings, _undo(data))


def read_choice(text: str) -> Choice:
    data = last_object(text)
    chosen = str(data.get("choice"))
    allowed = {g.value: g for g in (Grant.GO_ON, Grant.FRESH_BUDGET, Grant.SEND_BACK)}
    if chosen not in allowed and chosen != "drop":
        raise BadAnswerError(f"{chosen} is not one of the choices")
    if not data.get("why"):
        raise BadAnswerError("the choice has no reason")
    return Choice(
        allowed.get(chosen),
        str(data.get("question") or ""),
        str(data["why"]),
        tuple(str(o) for o in data.get("options") or ()),
        str(data.get("answer") or ""),
    )


SHAPED = ("story", "tasks", "criteria", "out_of_scope", "files", "size", "level", "lane")


@dataclass(frozen=True)
class Shaped:
    fields: dict[str, object]  # of the ticket, as plain data
    decisions: tuple[Choice, ...]  # what the ticket had left open


def read_shape(text: str) -> Shaped:
    data = last_object(text)
    if missing := [name for name in SHAPED if name not in data]:
        raise BadAnswerError(f"the ticket has no {', '.join(missing)}")
    try:
        decisions = tuple(
            Choice(
                None,
                str(d["question"]),
                str(d["why"]),
                tuple(str(o) for o in d.get("options") or ()),
                str(d["chosen"]),
            )
            for d in data.get("decisions") or ()
        )
    except (KeyError, TypeError, AttributeError) as error:
        raise BadAnswerError(f"a decision does not have the form: {error!r}") from error
    return Shaped({name: data[name] for name in SHAPED}, decisions)


def _undo(data: Mapping[str, Any]) -> Undo:
    try:
        return Undo(str(data.get("can_be_undone")).lower())
    except ValueError:
        return Undo.UNSURE
