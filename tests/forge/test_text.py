import pytest

from afk.domain.lifecycle import State
from afk.domain.tickets import Criterion, Detail, Kind, Method, Priority, Proof, Size, Ticket
from afk.forge.text import Face, face, items, parse, private_parts, sections

BODY = """<!-- made by a script -->
## User Story
A buyer wants to see the price.

## Context
Part of the shop.

## Tasks
- [ ] Read the price
  from the list
- [x] Show it

## Files to touch
- `src/price.py`

## Acceptance Criteria
- **AC1** 1. The page shows 5 EUR.
- **AC2** An unknown item shows "none".

## Verification
```json
{"verification": {
  "AC1": {"method": "ci", "test": "PriceTest.shows"},
  "AC2": {"method": "qa", "profile": "web"}
}}
```

## Out of scope
- Discounts

## Dependencies
- Blocked by #3
- Blocked by #4

## Effort Estimate
**M** · ~2h · priority P2 · order 30
"""


def test_every_known_section_becomes_a_field() -> None:
    got = parse(BODY)
    assert got.fields == {
        "story": "A buyer wants to see the price.",
        "tasks": ("Read the price\n  from the list", "Show it"),
        "files": ("src/price.py",),
        "criteria": (
            Criterion("AC1", "The page shows 5 EUR.", Proof(Method.CI, "PriceTest.shows")),
            Criterion("AC2", 'An unknown item shows "none".', Proof(Method.QA, "web")),
        ),
        "out_of_scope": ("Discounts",),
        "size": Size.M,
        "priority": Priority.P2,
        "order": 30,
        "details": (Detail("Context", "Part of the shop."),),
    }
    assert got.blocked_by == {3, 4}
    assert got.notes == []


def test_what_does_not_fit_is_kept_as_text_and_named() -> None:
    got = parse(
        "Hello\n\n## Acceptance criteria\n- It works\n\n## Risks\nMany\n\n"
        "## Verification\n```json\n{oops\n```\n\n## Effort Estimate\nsome"
    )
    assert got.fields["details"] == (
        Detail("", "Hello"),
        Detail("Acceptance criteria", "- It works"),
        Detail("Risks", "Many"),
        Detail("Verification", "```json\n{oops\n```"),
    )
    assert len(got.notes) == 5


@pytest.mark.parametrize("method", ["magic", ["ci"], None])
def test_an_unknown_proof_method_is_kept_as_text(method: object) -> None:
    text = f'## Verification\n```json\n{{"verification": {{"AC1": {{"method": "{method}"}}}}}}\n```'
    got = parse(text)
    assert got.notes == ["the proofs cannot be read and are kept as text"]


def test_a_proof_without_its_criterion_is_named() -> None:
    got = parse(BODY.replace("- **AC2** An unknown", "- **AC5** An unknown"))
    assert got.notes == ["proofs for criteria that do not exist: AC2"]


def test_questions_are_open_until_an_answer_is_written_down() -> None:
    asked = "## Open questions (must be answered)\n- Which colour?\n"
    assert parse(asked).fields["open_questions"] == ("Which colour?",)
    answered = parse(asked + "\n## Owner decisions\n- Blue\n")
    assert "open_questions" not in answered.fields
    assert [d.title for d in answered.details] == ["Owner decisions", "Answered questions"]


def test_a_heading_inside_a_code_block_is_no_heading() -> None:
    assert sections("## A\n```\n## B\n```\nend\n\n---\n## C\n---\n") == [
        ("A", "```\n## B\n```\nend")
    ]


def test_an_empty_list_has_no_points() -> None:
    assert items("_none_") == ()
    assert items("Plain words\n\n* One") == ("Plain words", "One")


TICKET = Ticket(
    1,
    "Show the price",
    Kind.EPIC,
    State.PARKED,
    story="A buyer wants to see the price.",
    tasks=("Read it",),
    criteria=(Criterion("AC1", "It shows 5 EUR.", Proof(Method.CI, "PriceTest.shows")),),
    out_of_scope=("Discounts",),
    files=("src/price.py",),
    details=(Detail("Context", "Part of the shop."), Detail("Comments", "Not for everybody.")),
    waiting="for the owner",
)


def test_the_public_face() -> None:
    assert face(TICKET, ["#3"]) == Face(
        "Show the price",
        """## User Story
A buyer wants to see the price.

## Context
Part of the shop.

## Tasks
- [ ] Read it

## Files to touch
- `src/price.py`

## Acceptance Criteria
- **AC1** It shows 5 EUR. _(Proof: CI runs `PriceTest.shows`)_

## Out of scope
- Discounts

## Dependencies
- Blocked by #3""",
        True,
        frozenset({"epic", "parked"}),
    )


@pytest.mark.parametrize(
    ("text", "what"),
    [
        ("see /" + "Users/somebody/notes", "path"),
        ("ghp_" + "a1" * 18, "token"),
        ("-----BEGIN RSA " + "PRIVATE KEY-----", "key"),
        ("on 192." + "168.1.20", "network"),
    ],
)
def test_private_things_are_found(text: str, what: str) -> None:
    [found] = private_parts(Face("Title", text, True, frozenset()))
    assert what in found


def test_ordinary_text_is_not_private() -> None:
    shown = Face("Version 10.2.3", "GET /u" + "sers/5 needs a token, 1.2.3.4", True, frozenset())
    assert private_parts(shown) == []
