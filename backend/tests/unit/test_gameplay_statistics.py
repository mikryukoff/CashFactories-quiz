import pytest

from backend.app.domain.enums import QuestionType
from backend.app.domain.gameplay import accuracy, mechanic_statistics


@pytest.mark.parametrize(
    ("correct", "total", "expected"),
    [(0, 5, 0), (5, 5, 100), (2, 3, 66.67), (1, 3, 33.33)],
)
def test_accuracy_rounds_once(correct: int, total: int, expected: float) -> None:
    assert accuracy(correct, total) == expected


def test_statistics_single_and_multiple_mechanics() -> None:
    text, image = QuestionType.MULTIPLE_CHOICE, QuestionType.IMAGE_GUESS
    stats = mechanic_statistics(
        ((text, True), (text, True), (text, False), (image, False), (image, True))
    )
    assert sum(s.total for s in stats) == 5
    assert sum(s.correct for s in stats) == 3
    assert sum(s.incorrect for s in stats) == 2
    assert {s.mechanic: s.accuracy for s in stats} == {text: 66.67, image: 50}
    single = mechanic_statistics(((text, True),) * 5)
    assert len(single) == 1 and single[0].accuracy == 100
