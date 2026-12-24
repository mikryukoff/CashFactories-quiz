"""Business rules for the editable, persisted form of a question."""

from backend.app.domain.enums import QuestionType
from backend.app.domain.models.quiz import (
    Question,
    QuestionOption,
    QuestionSource,
    validate_options,
)
from backend.app.domain.question_deduplication import question_text_key
from backend.app.domain.quiz_generation import QUESTIONS_PER_QUIZ


def validate_question_content(
    question: Question,
    options: tuple[QuestionOption, ...],
    sources: tuple[QuestionSource, ...],
) -> None:
    if not question_text_key(question.text) or not question.explanation.strip():
        raise ValueError("Question text and explanation are required")
    validate_options(options)
    if any(option.question_id != question.id for option in options):
        raise ValueError("Options must belong to the question")
    if (
        not sources
        or any(source.question_id != question.id for source in sources)
        or len({source.source_id for source in sources}) != len(sources)
    ):
        raise ValueError(
            "Distinct evidence sources belonging to the question are required"
        )
    if question.type == QuestionType.IMAGE_GUESS:
        if question.image_source_id not in {source.source_id for source in sources}:
            raise ValueError("Image must be among the supporting sources")
    elif question.image_source_id is not None:
        raise ValueError("Text question cannot have an image")


def validate_quiz_composition(
    quiz_id: int,
    questions: tuple[tuple[Question, str | None], ...],
    *,
    require_review: bool = True,
) -> None:
    if (
        len(questions) != QUESTIONS_PER_QUIZ
        or {q.position for q, _ in questions} != set(range(1, QUESTIONS_PER_QUIZ + 1))
        or any(q.quiz_id != quiz_id for q, _ in questions)
    ):
        raise ValueError("Quiz must contain five questions in distinct positions")
    if require_review and any(not q.is_reviewed for q, _ in questions):
        raise ValueError("All questions must be reviewed")
    keys = set()
    for question, image_digest in questions:
        if question.type == QuestionType.IMAGE_GUESS:
            if not image_digest:
                raise ValueError("Verified image is required")
            key = ("image", image_digest)
        else:
            key = ("text", question_text_key(question.text))
        if key in keys:
            raise ValueError("Duplicate questions in quiz")
        keys.add(key)
