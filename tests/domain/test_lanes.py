import pytest

from afk.domain.lanes import lane_for_change
from afk.domain.tickets import Lane

SENSITIVE = ("db/migrations/*", ".github/*", "*/login/*")


@pytest.mark.parametrize(
    ("lane", "files", "lines", "then"),
    [
        (Lane.FAST, ["a", "b", "c"], 80, Lane.FAST),
        (Lane.FAST, ["a", "b", "c", "d"], 1, Lane.STANDARD),
        (Lane.FAST, ["a"], 81, Lane.STANDARD),
        (Lane.FAST, [".github/workflows/ci.yml"], 1, Lane.CAREFUL),
        (Lane.STANDARD, ["a"] * 50, 5000, Lane.STANDARD),
        (Lane.STANDARD, ["src/login/form.ts"], 1, Lane.CAREFUL),
        (Lane.CAREFUL, ["a"], 1, Lane.CAREFUL),  # never down again
    ],
)
def test_the_real_change_moves_a_ticket_up_only(
    lane: Lane, files: list[str], lines: int, then: Lane
) -> None:
    got, why = lane_for_change(lane, files, lines, SENSITIVE)
    assert got is then
    assert bool(why) == (got is not lane)
