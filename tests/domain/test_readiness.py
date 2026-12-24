from dataclasses import replace

import pytest

from afk.domain.readiness import Builder, readiness_problems
from afk.domain.tickets import Criterion, Kind, Method, Proof, Size, Ticket

BUILDERS = (Builder(level=1, max_size=Size.S), Builder(level=2, max_size=Size.M))
GOOD = Ticket(
    number=1,
    title="Responsive cards",
    story="As a reader I want cards that fit my phone, so that I can use them on the way.",
    criteria=(
        Criterion(
            "AC1", "The card fits 360x800 and 1280x800.", Proof(Method.CI, "card fits both sizes")
        ),
    ),
    out_of_scope=("The database",),
    size=Size.M,
    level=2,
)


def criterion(number: int, text: str, method: Method = Method.DIFF, name: str = "") -> Criterion:
    return Criterion(f"AC{number}", text, Proof(method, name))


def test_a_complete_ticket_is_ready() -> None:
    assert readiness_problems(GOOD, BUILDERS) == []


@pytest.mark.parametrize(
    ("ticket", "problem"),
    [
        (replace(GOOD, kind=Kind.EPIC), "epic"),
        (replace(GOOD, story="Cards"), "goal"),
        (replace(GOOD, out_of_scope=(" ",)), "out of scope"),
        (replace(GOOD, open_questions=("Which colour?",)), "open questions"),
        (replace(GOOD, blocked_by=frozenset({1})), "blocked by itself"),
        (replace(GOOD, size=None), "no size"),
        (replace(GOOD, level=None), "no level"),
        (replace(GOOD, size=Size.L), "no configured agent takes size L at level 2"),
        (replace(GOOD, level=3), "no configured agent takes size M at level 3"),
        (replace(GOOD, criteria=()), "0 acceptance criteria"),
        (
            replace(GOOD, criteria=tuple(criterion(n, "x") for n in range(8))),
            "8 acceptance criteria",
        ),
        (replace(GOOD, criteria=(Criterion("AC1", "x"),)), "no proof declared"),
        (replace(GOOD, criteria=(criterion(1, "x"), criterion(1, "y"))), "used twice"),
    ],
)
def test_what_is_missing_is_named(ticket: Ticket, problem: str) -> None:
    got = readiness_problems(ticket, BUILDERS)
    assert len(got) == 1
    assert problem in got[0]


@pytest.mark.parametrize(
    ("text", "fine"),
    [
        ("Every valid input is accepted.", False),
        ("Valid ignored metadata does not change the result.", False),
        ('Unknown fields such as "x" are ignored.', True),
        ("Typing never starts a search.", True),
    ],
)
def test_a_criterion_must_not_be_open_ended(text: str, fine: bool) -> None:
    got = readiness_problems(replace(GOOD, criteria=(criterion(1, text),)), BUILDERS)
    assert (got == []) == fine


def test_a_check_by_hand_is_refused_except_after_the_merge() -> None:
    by_hand = criterion(1, "Manually verify the page at 360px in a desktop browser.")
    assert "by hand" in readiness_problems(replace(GOOD, criteria=(by_hand,)), BUILDERS)[0]
    late = criterion(
        2, "Manually verify the first deploy (after merge).", Method.AFTER_MERGE, "run push"
    )
    assert readiness_problems(replace(GOOD, criteria=(*GOOD.criteria, late)), BUILDERS) == []


def test_something_has_to_be_provable_before_the_merge() -> None:
    late = [
        criterion(n, "Main is green (after merge).", Method.AFTER_MERGE, "run push") for n in (2, 3)
    ]
    for criteria in ((late[0],), (*GOOD.criteria, *late)):
        got = readiness_problems(replace(GOOD, criteria=criteria), BUILDERS)
        assert got == ["more than one criterion for after the merge, or none for before it"]
