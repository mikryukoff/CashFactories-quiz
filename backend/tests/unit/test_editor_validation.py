from dataclasses import asdict, replace
from pathlib import Path

import pytest

from backend.app.domain.enums import Difficulty, QuestionType
from backend.app.domain.models.quiz import Question, QuestionOption, QuestionSource
from backend.app.domain.quiz_editor import (
    validate_question_content,
    validate_quiz_composition,
)
from backend.app.infrastructure.clients.http import WikimediaError
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from backend.app.infrastructure.files.stored_media import verify_stored_image
from backend.app.infrastructure.files.wikimedia_media import store_material_image

BASE = Question(
    id=1,
    quiz_id=1,
    text="Question 1?",
    explanation="Explanation",
    type=QuestionType.MULTIPLE_CHOICE,
    difficulty=Difficulty.MEDIUM,
    position=1,
    is_reviewed=True,
)
OPTIONS = tuple(
    QuestionOption(question_id=1, position=i, text=f"Answer {i}", is_correct=i == 1)
    for i in range(1, 5)
)
SOURCES = (QuestionSource(question_id=1, source_id=1, evidence="Evidence"),)


@pytest.mark.parametrize(
    "defect",
    [
        "no_text",
        "no_explanation",
        "wrong_question_option",
        "unicode_duplicate",
        "no_sources",
        "wrong_question_source",
        "duplicate_source",
        "image_without_link",
        "text_with_image",
    ],
)
def test_invalid_question_content(defect: str) -> None:
    question, options, sources = BASE, OPTIONS, SOURCES
    if defect == "no_text":
        question = replace(question, text="???")
    elif defect == "no_explanation":
        question = replace(question, explanation=" ")
    elif defect == "wrong_question_option":
        options = (replace(options[0], question_id=2), *options[1:])
    elif defect == "unicode_duplicate":
        options = (
            replace(options[0], text="Café"),
            replace(options[1], text="CAFE\u0301"),
            *options[2:],
        )
    elif defect == "no_sources":
        sources = ()
    elif defect == "wrong_question_source":
        sources = (replace(sources[0], question_id=2),)
    elif defect == "duplicate_source":
        sources = (*sources, *sources)
    elif defect == "image_without_link":
        question = replace(question, type=QuestionType.IMAGE_GUESS, image_source_id=2)
    else:
        question = replace(question, image_source_id=1)
    with pytest.raises(ValueError):
        validate_question_content(question, options, sources)


def test_valid_question_content() -> None:
    validate_question_content(BASE, OPTIONS, SOURCES)


@pytest.mark.parametrize(
    "defect",
    [
        "size",
        "position",
        "quiz",
        "unreviewed",
        "duplicate_text",
        "missing_image",
        "duplicate_image",
    ],
)
def test_invalid_ready_composition(defect: str) -> None:
    questions = [
        (replace(BASE, id=i, position=i, text=f"Question {i}?"), None)
        for i in range(1, 6)
    ]
    if defect == "size":
        questions.pop()
    elif defect == "position":
        questions[1] = (replace(questions[1][0], position=1), None)
    elif defect == "quiz":
        questions[1] = (replace(questions[1][0], quiz_id=2), None)
    elif defect == "unreviewed":
        questions[1] = (replace(questions[1][0], is_reviewed=False), None)
    elif defect == "duplicate_text":
        questions[1] = (replace(questions[1][0], text="QUESTION 1!!!"), None)
    elif defect == "missing_image":
        questions[0] = (
            replace(BASE, type=QuestionType.IMAGE_GUESS, image_source_id=2),
            None,
        )
    else:
        questions[0] = (
            replace(BASE, type=QuestionType.IMAGE_GUESS, image_source_id=2),
            "hash",
        )
        questions[1] = (
            replace(questions[1][0], type=QuestionType.IMAGE_GUESS, image_source_id=3),
            "hash",
        )
    with pytest.raises(ValueError):
        validate_quiz_composition(1, tuple(questions))


def test_different_images_may_have_identical_prompts() -> None:
    questions = tuple(
        (
            replace(
                BASE, id=i, position=i, type=QuestionType.IMAGE_GUESS, image_source_id=i
            ),
            str(i),
        )
        for i in range(1, 6)
    )
    validate_quiz_composition(1, questions)


@pytest.mark.parametrize("defect", ["path", "hash", "mime", "dimensions", "missing"])
async def test_stored_image_rejects_invalid_files(tmp_path: Path, defect: str) -> None:
    provider = FixtureProvider()
    image = (await provider.load("synthetic:biography")).images[0]
    data = await provider.read_image(image)
    name = await store_material_image(tmp_path, image, data)
    metadata = asdict(image)
    await verify_stored_image(tmp_path, name, {"image": metadata})
    if defect == "path":
        name = "../" + name
    elif defect == "hash":
        (tmp_path / name).write_bytes(b"corrupt")
    elif defect == "mime":
        metadata["mime"] = "image/jpeg" if image.mime != "image/jpeg" else "image/png"
    elif defect == "dimensions":
        metadata["width"] = image.width + 1
    else:
        (tmp_path / name).unlink()
    with pytest.raises(WikimediaError):
        await verify_stored_image(tmp_path, name, {"image": metadata})
