"""Reads what agents answer. Each ends its answer with one JSON object of a fixed form."""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from afk.domain.history import Grant, QaResult
from afk.domain.review import Answer, Cause, Disposition, Status
from afk.domain.tickets import Criterion, Method, Proof
from afk.domain.undo import Undo


class BadAnswerError(ValueError):
    """The answer has no usable result, so the run counts as one that came to nothing."""


class NoProofError(ValueError):
    """The analyst says that a criterion, as it is written, cannot be proven."""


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
    matters: bool = False
    parts: tuple["Part", ...] = ()  # more than one ticket takes its place


MOST_WORDS = 400  # characters of one sentence for the owner


def last_object(text: str) -> dict[str, Any]:
    """The last JSON object in a text that may have words and other braces around it."""
    decoder, found, at = json.JSONDecoder(), None, 0
    while (at := text.find("{", at)) >= 0:
        try:
            value, at = decoder.raw_decode(text, at)
        except json.JSONDecodeError as error:
            cut = error.msg.startswith("Unterminated") or error.pos >= len(text.rstrip())
            if cut and re.match(r'\{\s*"', text[at:]):
                # An earlier object may be a draft that says something else.
                raise BadAnswerError("the answer is cut off") from None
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


def read_choice(text: str, criteria: Sequence[str] = (), *, may_split: bool = False) -> Choice:
    data = last_object(text)
    chosen = str(data.get("choice"))
    parts: tuple[Part, ...] = ()
    if chosen == "split":
        if not may_split:
            raise BadAnswerError("this ticket is a part already and is not split again")
        if not isinstance(data.get("parts"), list):
            raise BadAnswerError("a split needs its parts")
        parts = _read_parts(data, criteria).parts
    allowed = {g.value: g for g in (Grant.GO_ON, Grant.FRESH_BUDGET, Grant.SEND_BACK)}
    if chosen not in allowed and chosen not in {"drop", "split"}:
        raise BadAnswerError(f"{chosen} is not one of the choices")
    if not data.get("why"):
        raise BadAnswerError("the choice has no reason")
    return Choice(
        allowed.get(chosen),
        str(data.get("question") or ""),
        str(data["why"]),
        tuple(str(o) for o in data.get("options") or ()),
        str(data.get("answer") or ""),
        parts=parts,
    )


@dataclass(frozen=True)
class Tried:
    """What QA saw."""

    result: QaResult
    passed: int
    failed: int
    text: str
    defects: tuple[str, ...] = ()  # besides what was asked


def read_tried(text: str, asked: Sequence[str]) -> Tried:
    data = last_object(text)
    try:
        checks = {str(c["id"]): (str(c["result"]), str(c["how"])) for c in data["checks"]}
        defects = tuple(str(d) for d in data.get("defects") or ())
    except (KeyError, TypeError, AttributeError) as error:
        raise BadAnswerError(f"the QA answer does not have the form: {error!r}") from error
    if missing := [i for i in asked if i not in checks]:
        raise BadAnswerError(f"QA says nothing about {', '.join(missing)}")
    if odd := {r for r, _ in checks.values()} - {"pass", "fail", "blocked"}:
        raise BadAnswerError(f"{', '.join(sorted(odd))} is no result")
    results = [r for r, _ in checks.values()]
    passed, failed = results.count("pass"), results.count("fail")
    result = (
        QaResult.FAIL if failed else QaResult.PASS if passed == len(results) else QaResult.MISSING
    )
    said = "\n".join(f"{i}: {r}, {how}" for i, (r, how) in checks.items())
    return Tried(result, passed, failed, said, defects)


# How test tools say how many tests ran, and how many of them failed.
_RAN = re.compile(
    r"(?:Ran|Executed) (\d+) tests?|(\d+) (?:tests? )?pass(?:ed|ing)?\b|Tests run: (\d+)"
    r"|test result: ok\. (\d+) passed|\bchecks[=:] ?(\d+)",
    re.IGNORECASE,
)


def count_tests(output: str) -> int:
    return max((int(next(g for g in m.groups() if g)) for m in _RAN.finditer(output)), default=0)


SHAPED = ("story", "tasks", "criteria", "out_of_scope", "files", "size", "level", "lane")


@dataclass(frozen=True)
class Part:
    """One of the tickets that a big one becomes. It is worked out on its own later."""

    title: str
    story: str
    after: tuple[int, ...]  # places in the list, from 0
    criteria: tuple[str, ...]  # the numbers of those it takes over


@dataclass(frozen=True)
class Shaped:
    fields: dict[str, object]  # of the ticket, as plain data; empty if it becomes several
    decisions: tuple[Choice, ...] = ()  # what the ticket had left open
    parts: tuple[Part, ...] = ()
    why: str = ""  # it is split
    left_over: tuple[str, ...] = ()  # wanted, but not in this ticket


MOST_PARTS = 8


def _read_parts(data: Mapping[str, Any], criteria: Sequence[str]) -> Shaped:
    try:
        parts = tuple(
            Part(
                str(p["title"]).strip(),
                str(p["story"]).strip(),
                tuple(int(a) - 1 for a in p.get("after") or ()),
                tuple(str(c) for c in p.get("takes_over") or ()) if criteria else (),
            )
            for p in data["parts"]
        )
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise BadAnswerError(f"the parts do not have the form: {error!r}") from error
    if not 2 <= len(parts) <= MOST_PARTS:
        raise BadAnswerError(f"a split makes 2 to {MOST_PARTS} parts, not {len(parts)}")
    if not all(p.title and p.story for p in parts):
        raise BadAnswerError("each part needs a title and a story")
    if any(not 0 <= a < i for i, p in enumerate(parts) for a in p.after):
        raise BadAnswerError("a part can only come after parts that stand before it in the list")
    taken = [c for p in parts for c in p.criteria]
    if lost := [c for c in criteria if c not in taken]:
        raise BadAnswerError(f"no part takes over {', '.join(lost)}")
    if odd := sorted(set(taken) - set(criteria)):
        raise BadAnswerError(f"the ticket has no criterion {', '.join(odd)[:200]}")
    if twice := sorted({c for c in taken if taken.count(c) > 1}):
        raise BadAnswerError(f"more than one part takes over {', '.join(twice)}")
    return Shaped({}, parts=parts, why=str(data.get("why") or ""))


def read_shape(text: str, criteria: Sequence[str] = (), *, may_split: bool = True) -> Shaped:
    """`criteria`: the numbers of those that the ticket has already."""
    data = last_object(text)
    if data.get("parts"):
        if not may_split:
            raise BadAnswerError("this ticket is a part already and is not split again")
        return _read_parts(data, criteria)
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
                d.get("matters") is True,
            )
            for d in data.get("decisions") or ()
        )
    except (KeyError, TypeError, AttributeError) as error:
        raise BadAnswerError(f"a decision does not have the form: {error!r}") from error
    left_over = data.get("left_over") or []
    if not isinstance(left_over, list):
        raise BadAnswerError("`left_over` must be a list")
    fields = {name: data[name] for name in SHAPED}
    return Shaped(fields, decisions, left_over=tuple(map(str, left_over)))


def read_proofs(text: str, criteria: Sequence[Criterion]) -> tuple[Criterion, ...]:
    """The same criteria with their proofs. Not a word of them comes from the answer."""
    data = last_object(text)
    if cannot := data.get("cannot"):
        raise NoProofError("; ".join(f"{i}: {why}" for i, why in dict(cannot).items()))
    try:
        found = {str(p["id"]): Proof(Method(p["method"]), str(p["name"])) for p in data["proofs"]}
    except (KeyError, TypeError, ValueError) as error:
        raise BadAnswerError(f"the proofs do not have the form: {error!r}") from error
    asked = [c.id for c in criteria if c.proof is None]
    if set(found) != set(asked):
        raise BadAnswerError(f"needs exactly one proof for each of {', '.join(asked)}")
    return tuple(replace(c, proof=c.proof or found[c.id]) for c in criteria)


def for_the_owner(text: str) -> dict[str, object]:
    """What an agent of any role says beside its own work. Nothing of it is needed to go on."""
    try:
        data = last_object(text)
    except BadAnswerError:
        return {}
    out: dict[str, object] = {}
    if isinstance(tried := data.get("try_it"), str) and tried.strip():
        out["try_it"] = tried.strip()[:MOST_WORDS]
    waits = data.get("waits")
    if isinstance(waits, dict) and _undo(data) is not Undo.YES:
        names = ("lost", "if_yes", "if_no", "advice")
        said = {n: str(waits[n]).strip()[:MOST_WORDS] for n in names if waits.get(n)}
        out |= {"waits": said} if said else {}
    return out


def _undo(data: Mapping[str, Any]) -> Undo:
    try:
        return Undo(str(data.get("can_be_undone")).lower())
    except ValueError:
        return Undo.UNSURE
