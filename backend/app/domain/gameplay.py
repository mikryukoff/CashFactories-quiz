"""Pure statistics for completed quiz attempts."""

from collections import defaultdict
from dataclasses import dataclass

from backend.app.domain.enums import QuestionType


def accuracy(correct: int, total: int) -> float:
    """Percentage rounded once to two decimal places."""
    if total < 1 or not 0 <= correct <= total:
        raise ValueError("Invalid answer totals")
    return round(100 * correct / total, 2)


@dataclass(frozen=True, slots=True)
class MechanicStatistics:
    mechanic: QuestionType
    total: int
    correct: int
    incorrect: int
    accuracy: float


def mechanic_statistics(
    answers: tuple[tuple[QuestionType, bool], ...],
) -> tuple[MechanicStatistics, ...]:
    grouped: dict[QuestionType, list[bool]] = defaultdict(list)
    for mechanic, is_correct in answers:
        grouped[mechanic].append(is_correct)
    return tuple(
        MechanicStatistics(
            mechanic=mechanic,
            total=len(values),
            correct=sum(values),
            incorrect=len(values) - sum(values),
            accuracy=accuracy(sum(values), len(values)),
        )
        for mechanic, values in sorted(grouped.items())
    )
