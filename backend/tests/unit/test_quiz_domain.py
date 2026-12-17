from dataclasses import replace
from datetime import UTC, datetime

import pytest

from backend.app.domain.enums import (
    AdaptationEventType,
    AttemptStatus,
    Difficulty,
    QuestionType,
    SourceStatus,
    SourceType,
)
from backend.app.domain.models.quiz import (
    AdaptationEvent,
    AdaptationProfile,
    Attempt,
    AttemptQuestion,
    GenerationJob,
    Question,
    QuestionOption,
    QuestionSource,
    Quiz,
    Source,
    Topic,
    validate_options,
)

NOW = datetime.now(UTC)
TOPIC = Topic(
    external_id="wiki:1",
    title="Topic",
    description="",
    category="science",
    source_url="https://example.org",
    image_url=None,
    popularity_value=10,
    popularity_rank=1,
    popularity_date=NOW.date(),
    fetched_at=NOW,
)
JOB = GenerationJob(topic_id=1, user_id=1, request_id="request")
QUIZ = Quiz(topic_id=1, generation_job_id=1, title="Quiz", description="", variant=1)
QUESTION = Question(
    quiz_id=1,
    text="Question?",
    explanation="Evidence",
    type=QuestionType.MULTIPLE_CHOICE,
    difficulty=Difficulty.MEDIUM,
    position=1,
)
ATTEMPT = Attempt(quiz_id=1, user_id=1, started_at=NOW)
SNAPSHOT = AttemptQuestion(
    attempt_id=1,
    question_id=1,
    question_revision=1,
    question_snapshot={"text": "Q"},
    difficulty=Difficulty.MEDIUM,
)
PROFILE = AdaptationProfile(user_id=1, topic_id=1)
EVENT = AdaptationEvent(
    profile_id=1,
    event_type=AdaptationEventType.RESET,
    old_difficulty=Difficulty.HARD,
    new_difficulty=Difficulty.MEDIUM,
    reason="reset",
)
OPTIONS = tuple(
    QuestionOption(question_id=1, text=f"Option {i}", position=i, is_correct=i == 1)
    for i in range(1, 5)
)


@pytest.mark.parametrize(
    ("entity", "changes"),
    [
        (TOPIC, {"external_id": ""}),
        (TOPIC, {"popularity_rank": 0}),
        (TOPIC, {"popularity_value": -1}),
        (JOB, {"request_id": ""}),
        (JOB, {"progress": -1}),
        (JOB, {"progress": 101}),
        (JOB, {"retry_count": -1}),
        (QUIZ, {"variant": 6}),
        (QUESTION, {"position": 0}),
        (QUESTION, {"revision": 0}),
        (QUESTION, {"difficulty": 4}),
        (QUESTION, {"type": QuestionType.IMAGE_GUESS}),
        (OPTIONS[0], {"text": " "}),
        (OPTIONS[0], {"position": 5}),
        (QuestionSource(question_id=1, source_id=1, evidence="fact"), {"evidence": ""}),
        (ATTEMPT, {"score": 6}),
        (ATTEMPT, {"max_score": 0}),
        (ATTEMPT, {"status": AttemptStatus.COMPLETED}),
        (SNAPSHOT, {"question_revision": 0}),
        (SNAPSHOT, {"question_snapshot": {}}),
        (SNAPSHOT, {"shown_position": 6}),
        (SNAPSHOT, {"selected_option_id": 1}),
        (SNAPSHOT, {"answered_at": NOW, "selected_option_id": 1, "is_correct": True}),
        (PROFILE, {"difficulty_level": 0}),
        (PROFILE, {"correct_answers": 1}),
        (PROFILE, {"correct_streak": 2}),
        (PROFILE, {"correct_streak": 1, "incorrect_streak": 1}),
        (EVENT, {"old_difficulty": 4}),
        (EVENT, {"event_type": AdaptationEventType.ANSWER}),
        (EVENT, {"reason": ""}),
    ],
)
def test_invalid_entities(entity: object, changes: dict) -> None:
    with pytest.raises(ValueError):
        replace(entity, **changes)


def test_valid_entities() -> None:
    assert Source(
        topic_id=1,
        type=SourceType.FACT,
        status=SourceStatus.READY,
        title="Fact",
        url="https://example.org",
        content="fact",
        media_path=None,
        license=None,
        author=None,
        source_metadata={"id": 1},
        fetched_at=NOW,
    ).source_metadata == {"id": 1}
    assert replace(JOB, progress=100).progress == 100
    assert replace(QUESTION, type=QuestionType.IMAGE_GUESS, image_source_id=1)
    assert replace(ATTEMPT, status=AttemptStatus.COMPLETED, completed_at=NOW)
    assert replace(
        SNAPSHOT,
        shown_position=1,
        answered_at=NOW,
        selected_option_id=123,
        is_correct=False,
    )
    assert PROFILE.difficulty_level == 2
    assert replace(EVENT, event_type=AdaptationEventType.ANSWER, attempt_question_id=1)


@pytest.mark.parametrize(
    "options",
    [
        OPTIONS[:3],
        (replace(OPTIONS[0], is_correct=False), *OPTIONS[1:]),
        (OPTIONS[0], replace(OPTIONS[1], is_correct=True), *OPTIONS[2:]),
        (OPTIONS[0], replace(OPTIONS[1], text=" OPTION   1 "), *OPTIONS[2:]),
        (OPTIONS[0], replace(OPTIONS[1], question_id=2), *OPTIONS[2:]),
        (OPTIONS[0], replace(OPTIONS[1], position=1), *OPTIONS[2:]),
    ],
)
def test_invalid_option_sets(options: tuple[QuestionOption, ...]) -> None:
    with pytest.raises(ValueError):
        validate_options(options)


def test_valid_options() -> None:
    validate_options(OPTIONS)
