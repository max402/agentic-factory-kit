import pytest

from afk.domain.staffing import Candidate, reviewers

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
        # More effort does not make it another model.
        ([SMALL, STRONG], []),
        ([OTHER_STRONG, STRONG], []),
    ],
)
def test_stronger_ones_review_or_another_model_of_the_same_level(
    authors: list[Candidate], expected: list[Candidate]
) -> None:
    assert reviewers(POOL, authors) == expected


def test_a_change_without_an_author_is_a_mistake() -> None:
    with pytest.raises(ValueError, match="author"):
        reviewers(POOL, [])
