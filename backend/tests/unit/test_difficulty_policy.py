from dataclasses import replace

import pytest

from backend.app.domain.difficulty_policy import apply_answer, question_priority
from backend.app.domain.enums import Difficulty
from backend.app.domain.models.quiz import AdaptationProfile


@pytest.mark.parametrize(
    ("level", "answers", "end", "hits", "misses", "reason"),
    [
        (2, "11", 3, 0, 0, "increase"),
        (2, "00", 1, 0, 0, "decrease"),
        (2, "10", 2, 0, 1, "unchanged"),
        (2, "01", 2, 1, 0, "unchanged"),
        (3, "11", 3, 0, 0, "upper_bound"),
        (1, "00", 1, 0, 0, "lower_bound"),
        (1, "1111", 3, 0, 0, "increase"),
        (3, "0000", 1, 0, 0, "decrease"),
        (2, "11111000", 2, 0, 1, "unchanged"),
        (2, "00000111", 2, 1, 0, "unchanged"),
    ],
)
def test_policy(
    level: int, answers: str, end: int, hits: int, misses: int, reason: str
) -> None:
    initial = AdaptationProfile(user_id=1, topic_id=2)
    assert initial.difficulty_level == 2
    assert initial.correct_streak == initial.incorrect_streak == 0
    assert initial.correct_answers == initial.total_answers == 0
    profile = replace(initial, difficulty_level=Difficulty(level))
    for index, answer in enumerate(answers, 1):
        before = replace(profile)
        updated, transition = apply_answer(profile, answer == "1")
        assert profile == before and profile is not updated
        assert updated.total_answers == index
        assert updated.correct_answers == answers[:index].count("1")
        assert (updated.user_id, updated.topic_id) == (1, 2)
        assert 1 <= updated.difficulty_level <= 3
        profile = updated
    assert transition == reason
    assert profile.difficulty_level == end
    assert (profile.correct_streak, profile.incorrect_streak) == (hits, misses)


@pytest.mark.parametrize(
    ("target", "levels", "expected"),
    [
        (2, [1, 3, 2, 2, 1], 3),
        (3, [1, 2, 1], 2),
        (2, [3, 1], 1),
        (2, [1, 3], 1),
        (1, [3] * 5, 1),
        (None, [1, 2, 3], 1),
    ],
)
def test_selection(target: int | None, levels: list[int], expected: int) -> None:
    priorities = [
        question_priority(
            Difficulty(target) if target else None, Difficulty(level), pos, 10 - pos
        )
        for pos, level in enumerate(levels, 1)
    ]
    assert min(reversed(priorities))[1] == expected
    assert question_priority(None, Difficulty.EASY, 1, 2) < question_priority(
        None, Difficulty.EASY, 1, 3
    )
