"""The text of an issue: read once by the import, written by the mirror."""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from afk.domain.lifecycle import FINISHED, State
from afk.domain.tickets import Criterion, Detail, Kind, Method, Priority, Proof, Size, Ticket

# Details that outsiders may see. Everything else stays on the board.
PUBLIC_DETAILS = ("Context", "Interfaces", "Examples")
MANAGED_LABELS = {"epic", "parked"}

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_JSON = re.compile(r"```(?:json)?\s*\n(.*?)\n\s*```", re.DOTALL)
_ITEM = re.compile(r"[-*]\s+(?:\[[ xX]\]\s+)?(.*)")
_CRITERION = re.compile(r"\*\*(AC\d+)\*\*:?\s*(?:\d+\.\s+)?(.*)", re.DOTALL)
_SIZE = re.compile(r"\*\*(XS|S|M|L)\*\*")
_PRIORITY = re.compile(r"\bpriority \**P([0-3])\b\**(?: · order (\d+))?")
_NAME_OF = {
    Method.CI: ("test", "job", "name"),
    Method.QA: ("profile", "name"),
    Method.AFTER_MERGE: ("check", "test", "job", "name"),
}


@dataclass
class Parsed:
    """What an issue's text says."""

    fields: dict[str, object] = field(default_factory=dict)
    criteria: list[Criterion] = field(default_factory=list)
    details: list[Detail] = field(default_factory=list)
    blocked_by: set[int] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)  # what did not fit into a field


def parse(body: str) -> Parsed:
    out = Parsed()
    proofs: dict[str, Proof] = {}
    questions = ""
    for title, text in sections(_COMMENT.sub("", body)):
        name = title.lower()
        if name in ("user story", "story"):
            out.fields["story"] = text
        elif name == "tasks":
            out.fields["tasks"] = items(text)
        elif name == "files to touch":
            out.fields["files"] = tuple(i.strip("`") for i in items(text))
        elif name == "out of scope":
            out.fields["out_of_scope"] = items(text)
        elif name == "acceptance criteria":
            _criteria(title, text, out)
        elif name == "verification":
            proofs = _proofs(title, text, out)
        elif name == "dependencies":
            out.blocked_by = {int(n) for n in re.findall(r"#(\d+)", text)}
        elif name == "effort estimate":
            _effort(text, out)
        elif name.startswith("open questions"):
            questions = text
        else:
            out.details.append(Detail(title, text))
            if title not in PUBLIC_DETAILS and name != "owner decisions":
                out.notes.append(f'"{title or "Text before the first heading"}" is kept as text')
    _add_proofs(out, proofs)
    _add_questions(out, questions)
    out.fields["details"] = tuple(out.details)
    return out


def sections(body: str) -> list[tuple[str, str]]:
    """Heading and text of each second-level section, and what stands before the first."""
    found: list[tuple[str, list[str]]] = [("", [])]
    fenced = False
    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if not fenced and line.startswith("## "):
            found.append((line[3:].strip(), []))
        else:
            found[-1][1].append(line)
    cleaned = ((title, "\n".join(lines).strip().removesuffix("\n---")) for title, lines in found)
    return [(title, text.strip()) for title, text in cleaned if text.strip() not in ("", "---")]


def items(text: str) -> tuple[str, ...]:
    """The points of a list. An indented line belongs to its point, other text is one of its own."""
    out: list[str] = []
    for line in text.splitlines():
        if point := _ITEM.match(line):
            out.append(point[1].strip())
        elif line.startswith((" ", "\t")) and line.strip() and out:
            out[-1] += "\n" + line.rstrip()
        elif line.strip() and line.strip().strip("_").lower() not in ("none", "---"):
            out.append(line.strip())
    return tuple(out)


def _criteria(title: str, text: str, out: Parsed) -> None:
    found = [_CRITERION.fullmatch(i) for i in items(text)]
    if found and all(found):
        out.criteria = [Criterion(m[1], m[2].strip()) for m in found if m]
    else:
        out.details.append(Detail(title, text))
        out.notes.append("the acceptance criteria have no numbers and are kept as text")


def _proofs(title: str, text: str, out: Parsed) -> dict[str, Proof]:
    try:
        block = _JSON.search(text)
        doc = json.loads(block[1])["verification"] if block else {}
        got = {str(k).upper(): _proof(v) for k, v in doc.items()}
    except (ValueError, KeyError, AttributeError, TypeError):
        got = {}
    if not got:
        out.details.append(Detail(title, text))
        out.notes.append("the proofs cannot be read and are kept as text")
    return got


def _proof(entry: Mapping[str, str]) -> Proof:
    method = Method(entry["method"])
    name = next((entry[k] for k in _NAME_OF.get(method, ()) if entry.get(k)), "")
    return Proof(method, str(name).strip())


def _add_proofs(out: Parsed, proofs: dict[str, Proof]) -> None:
    out.criteria = [replace(c, proof=proofs.pop(c.id, None)) for c in out.criteria]
    out.fields["criteria"] = tuple(out.criteria)
    if proofs:
        out.notes.append(f"proofs for criteria that do not exist: {', '.join(sorted(proofs))}")


def _add_questions(out: Parsed, text: str) -> None:
    """Questions next to written answers are history. Without an answer they are open."""
    if not text:
        return
    if any(d.title.lower() == "owner decisions" for d in out.details):
        out.details.append(Detail("Answered questions", text))
    else:
        out.fields["open_questions"] = items(text)


def _effort(text: str, out: Parsed) -> None:
    size, priority = _SIZE.search(text), _PRIORITY.search(text)
    if size:
        out.fields["size"] = Size[size[1]]
    if priority:
        out.fields["priority"] = Priority(int(priority[1]))
        out.fields["order"] = int(priority[2]) if priority[2] else None
    if not size or not priority:
        out.notes.append("the effort line has no size or no priority")


# ---------------------------------------------------------------------------------- writing


@dataclass(frozen=True)
class Face:
    """What GitHub shows of a ticket."""

    title: str
    body: str
    open: bool
    labels: frozenset[str]  # only the ones that afk manages


def face(ticket: Ticket, blockers: Iterable[str]) -> Face:
    """`blockers`: how to name the tickets it waits for."""
    details = {d.title: d.text for d in ticket.details}
    criteria = [f"- **{c.id}** {c.text}{_proof_words(c.proof)}" for c in ticket.criteria]
    parts = [
        ("User Story", ticket.story),
        ("Context", details.get("Context", "")),
        ("Tasks", _points(ticket.tasks, "- [ ] ")),
        ("Files to touch", _points([f"`{f}`" for f in ticket.files])),
        *((name, details.get(name, "")) for name in PUBLIC_DETAILS if name != "Context"),
        ("Acceptance Criteria", "\n".join(criteria)),
        ("Out of scope", _points(ticket.out_of_scope)),
        ("Dependencies", _points([f"Blocked by {b}" for b in blockers])),
    ]
    labels = {"epic": ticket.kind is Kind.EPIC, "parked": ticket.state is State.PARKED}
    return Face(
        ticket.title,
        "\n\n".join(f"## {title}\n{text}" for title, text in parts if text),
        ticket.state not in FINISHED,
        frozenset(name for name, on in labels.items() if on),
    )


def _points(texts: Iterable[str], mark: str = "- ") -> str:
    return "\n".join(mark + t for t in texts)


def _proof_words(proof: Proof | None) -> str:
    if not proof:
        return ""
    words = {
        Method.CI: "CI runs",
        Method.DIFF: "the change itself",
        Method.RUNS: "the run history",
        Method.QA: "QA profile",
        Method.AFTER_MERGE: "after the merge:",
    }[proof.method]
    return f" _(Proof: {words}{f' `{proof.name}`' if proof.name else ''})_"


# Things that never belong into a public text.
_PRIVATE = {
    "a private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "a token": re.compile(
        r"\b(gh[pousr]_\w{20,}|github_pat_\w{20,}|sk-[\w-]{20,}|AKIA[A-Z0-9]{16}|xox[a-z]-[\w-]{10,})"
    ),
    "a path on somebody's computer": re.compile(r"(/(Users|home)/|[A-Z]:\\(Users)\\)\w+"),
    "an address in a private network": re.compile(
        r"\b(10\.\d{1,3}|192\.168|172\.(1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b"
    ),
}


def private_parts(shown: Face) -> list[str]:
    text = f"{shown.title}\n{shown.body}"
    return [what for what, pattern in _PRIVATE.items() if pattern.search(text)]
