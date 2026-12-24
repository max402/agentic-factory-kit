import pytest

from afk.domain.staffing import (
    Candidate,
    Offer,
    Window,
    able,
    independent,
    offer,
    ranked,
    reviewers,
)

SMALL = Candidate("small", "model-a", 1)
MIDDLE = Candidate("middle", "model-b", 2, "high")
STRONG = Candidate("strong", "model-c", 3, "low")
STRONG_HARDER = Candidate("strong-harder", "model-c", 3, "high")
OTHER_STRONG = Candidate("other-strong", "model-d", 3)
POOL = (STRONG_HARDER, SMALL, MIDDLE, STRONG)


@pytest.mark.parametrize(
    ("authors", "expected"),
    [
        ([SMALL], [STRONG_HARDER, MIDDLE, STRONG]),
        ([MIDDLE], [STRONG_HARDER, STRONG]),
        ([SMALL, MIDDLE, SMALL], [STRONG_HARDER, STRONG]),
        ([OTHER_STRONG], [STRONG_HARDER, STRONG]),
        # More effort does not make it another model. Then the strongest of the pool do it.
        ([SMALL, STRONG], [STRONG_HARDER, STRONG]),
        ([OTHER_STRONG, STRONG], [STRONG_HARDER, STRONG]),
    ],
)
def test_stronger_ones_review_or_another_model_of_the_same_level(
    authors: list[Candidate], expected: list[Candidate]
) -> None:
    assert reviewers(POOL, authors) == expected


def test_a_change_without_an_author_is_a_mistake() -> None:
    with pytest.raises(ValueError, match="author"):
        reviewers(POOL, [])


def test_the_report_can_tell_who_is_independent() -> None:
    assert independent(STRONG, [MIDDLE, SMALL])
    assert independent(STRONG, [OTHER_STRONG])
    assert not independent(STRONG_HARDER, [STRONG])
    assert not independent(MIDDLE, [STRONG])
    assert reviewers([SMALL, MIDDLE], [STRONG]) == [MIDDLE]
    assert reviewers([], [STRONG]) == []


def test_a_level_leaves_out_the_weaker_ones() -> None:
    assert able(POOL, 2) == [STRONG_HARDER, MIDDLE, STRONG]


DAY = 86400.0
NOW = 1000 * DAY


def week(used: float, days_left: float, model: str = "") -> Window:
    return Window("weekly", used, NOW + days_left * DAY, 7 * DAY, model)


def test_what_is_lost_sooner_is_used_first() -> None:
    late, early = offer([week(60, 1)], "m", NOW, 0), offer([week(40, 6)], "m", NOW, 0)
    assert late.spare == pytest.approx(0.4 * 7)
    assert early.spare == pytest.approx(0.6 * 7 / 6)


def test_the_tightest_window_decides() -> None:
    short = Window("5 hour", 90, NOW + 5 * 3600, 5 * 3600)
    assert offer([week(0, 7), short], "m", NOW, 0).spare == pytest.approx(0.1)


def test_the_reserve_stays_with_the_owner() -> None:
    assert offer([week(70, 7)], "m", NOW, 30).blocked == "weekly limit: 70 % used, 30 % kept"
    assert offer([week(65, 7)], "m", NOW, 30).spare == pytest.approx(5 / 70)


def test_windows_that_do_not_count() -> None:
    assert offer([], "m", NOW, 5) == Offer()
    assert offer([week(100, -1)], "m", NOW, 5) == Offer()
    big_only = [week(100, 3, "Big")]
    assert offer(big_only, "vendor-small-1", NOW, 5) == Offer()
    assert offer(big_only, "vendor-big-1", NOW, 5).blocked


def test_a_window_without_times_counts_by_what_is_left() -> None:
    assert offer([Window("plan", 25)], "m", NOW, 0).spare == pytest.approx(0.75)


def test_the_most_to_spare_starts_and_the_order_settles_a_tie() -> None:
    offers = {"small": Offer(0.5), "middle": Offer(), "strong": Offer(9, "limit")}
    offers["strong-harder"] = Offer(0.5)
    assert ranked(POOL, offers) == [MIDDLE, STRONG_HARDER, SMALL]
