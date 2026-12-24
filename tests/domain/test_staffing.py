import pytest

from afk.domain.staffing import Candidate, reviewers

SMALL = Candidate("small", 1)
MIDDLE = Candidate("middle", 2, "high")
STRONG = Candidate("strong", 3, "low")
STRONG_TOO = Candidate("strong-too", 3, "high")
POOL = (STRONG_TOO, SMALL, MIDDLE, STRONG)


@pytest.mark.parametrize(
    ("authors", "expected"),
    [
        ([0], [STRONG_TOO, SMALL, MIDDLE, STRONG]),
        ([1], [STRONG_TOO, MIDDLE, STRONG]),
        ([2], [STRONG_TOO, STRONG]),
        ([1, 2, 1], [STRONG_TOO, STRONG]),
        ([1, 3], []),
    ],
)
def test_only_stronger_ones_review_and_the_pool_keeps_its_order(
    authors: list[int], expected: list[Candidate]
) -> None:
    assert reviewers(POOL, authors) == expected


def test_a_change_without_an_author_is_a_mistake() -> None:
    with pytest.raises(ValueError, match="author"):
        reviewers(POOL, [])
