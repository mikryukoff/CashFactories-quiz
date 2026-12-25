"""Topic-level difficulty transitions, independent of question availability."""

from dataclasses import replace
from enum import StrEnum

from backend.app.domain.enums import Difficulty
from backend.app.domain.models.quiz import AdaptationProfile


class TransitionReason(StrEnum):
    UNCHANGED = "unchanged"
    INCREASE = "increase"
    DECREASE = "decrease"
    UPPER_BOUND = "upper_bound"
    LOWER_BOUND = "lower_bound"
    RESET = "reset"


def question_priority(
    target: Difficulty | None, difficulty: Difficulty, position: int, question_id: int
) -> tuple[int, int, int]:
    """Preview has no target and follows source order."""
    distance = 0 if target is None else abs(target - difficulty)
    return distance, position, question_id


def apply_answer(
    profile: AdaptationProfile, correct: bool
) -> tuple[AdaptationProfile, TransitionReason]:
    level = profile.difficulty_level
    hits = profile.correct_streak + 1 if correct else 0
    misses = 0 if correct else profile.incorrect_streak + 1
    reason = TransitionReason.UNCHANGED
    if hits == 2:
        hits = 0
        if level == Difficulty.HARD:
            reason = TransitionReason.UPPER_BOUND
        else:
            level = Difficulty(level + 1)
            reason = TransitionReason.INCREASE
    elif misses == 2:
        misses = 0
        if level == Difficulty.EASY:
            reason = TransitionReason.LOWER_BOUND
        else:
            level = Difficulty(level - 1)
            reason = TransitionReason.DECREASE
    return replace(
        profile,
        difficulty_level=level,
        correct_streak=hits,
        incorrect_streak=misses,
        total_answers=profile.total_answers + 1,
        correct_answers=profile.correct_answers + int(correct),
    ), reason
