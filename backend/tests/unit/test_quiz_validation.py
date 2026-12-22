from dataclasses import replace

import pytest

from backend.app.domain.enums import QuestionType
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.question_candidate import QuestionCandidate
from backend.app.domain.quiz_generation import (
    InsufficientMaterials,
    QuizPackage,
    generate_package,
)
from backend.app.domain.quiz_validation import PackageValidationError, validate_package
from backend.app.infrastructure.files.fixture_provider import FixtureProvider


def replace_question(
    package: QuizPackage, original: QuestionCandidate, replacement: QuestionCandidate
) -> QuizPackage:
    return replace(
        package,
        quizzes=tuple(
            replace(
                quiz,
                questions=tuple(
                    replacement if q.id == original.id else q for q in quiz.questions
                ),
            )
            for quiz in package.quizzes
        ),
    )


@pytest.mark.parametrize("slug", ["biography", "culture", "cinema"])
@pytest.mark.parametrize("seed", [7, 42, 97])
async def test_validate_package(slug: str, seed: int) -> None:
    snapshot = normalize_materials(
        await FixtureProvider().load(f"synthetic:{slug}")
    ).snapshot
    validate_package(generate_package(snapshot, seed=seed), snapshot)


@pytest.mark.parametrize(
    "defect",
    [
        "wording",
        "explanation",
        "false_fact",
        "wrong_distractor_label",
        "unknown_distractor_evidence",
        "unknown_correct_evidence",
        "wrong_path",
        "wrong_difficulty",
        "wrong_origin",
        "duplicate",
        "missing_quiz",
        "missing_question",
        "missing_image",
        "tampered_image",
        "missing_evidence",
        "wrong_correct_id",
        "duplicate_option",
    ],
)
async def test_invalid_package_rejected(defect: str) -> None:
    snapshot = normalize_materials(
        await FixtureProvider().load("synthetic:biography")
    ).snapshot
    package = generate_package(snapshot)
    questions = tuple(q for quiz in package.quizzes for q in quiz.questions)
    candidate = next(q for q in questions if q.fact and q.relation_path)
    assert candidate.fact is not None
    if defect == "wording":
        changed = replace(candidate, text="Выдуманный вопрос?")
    elif defect == "explanation":
        changed = replace(candidate, explanation="Выдуманное объяснение")
    elif defect == "false_fact":
        changed = replace(
            candidate, fact=replace(candidate.fact, evidence_ids=("fake",))
        )
    elif defect in (
        "wrong_distractor_label",
        "unknown_distractor_evidence",
        "unknown_correct_evidence",
    ):
        option = next(
            o
            for o in candidate.options
            if (o.id == candidate.correct_option_id)
            == (defect == "unknown_correct_evidence")
        )
        if defect == "wrong_distractor_label":
            altered = replace(option, text="Поддельное название")
        else:
            altered = replace(
                option, provenance=replace(option.provenance, evidence_ids=("fake",))
            )
        changed = replace(
            candidate,
            options=tuple(
                altered if o.id == option.id else o for o in candidate.options
            ),
        )
    elif defect == "wrong_path":
        changed = replace(candidate, relation_path=())
    elif defect == "wrong_difficulty":
        changed = replace(candidate, difficulty=1 if candidate.difficulty != 1 else 3)
    elif defect == "wrong_origin":
        changed = replace(candidate, origin=replace(candidate.origin, revision="fake"))
    elif defect == "duplicate":
        changed = questions[0] if questions[0] != candidate else questions[1]
    elif defect == "missing_quiz":
        package = replace(package, quizzes=package.quizzes[:-1])
        changed = candidate
    elif defect == "missing_question":
        quiz = package.quizzes[0]
        package = replace(
            package,
            quizzes=(
                replace(quiz, questions=quiz.questions[:-1]),
                *package.quizzes[1:],
            ),
        )
        changed = candidate
    elif defect in ("missing_image", "tampered_image"):
        candidate = next(q for q in questions if q.type == QuestionType.IMAGE_GUESS)
        assert candidate.image is not None
        if defect == "missing_image":
            snapshot = replace(
                snapshot,
                images=tuple(i for i in snapshot.images if i != candidate.image),
            )
            changed = candidate
        else:
            image = replace(
                candidate.image, source=replace(candidate.image.source, sha256="a" * 64)
            )
            changed = replace(candidate, image=image)
    elif defect == "missing_evidence":
        snapshot = replace(
            snapshot,
            evidence=tuple(
                e for e in snapshot.evidence if e.id not in candidate.evidence_ids
            ),
        )
        changed = candidate
    elif defect == "wrong_correct_id":
        changed = replace(candidate)
        object.__setattr__(changed, "correct_option_id", "fake")
    else:
        changed = replace(candidate)
        object.__setattr__(changed, "options", (candidate.options[0],) * 4)
    package = replace_question(package, candidate, changed)
    with pytest.raises(PackageValidationError):
        validate_package(package, snapshot)


async def test_all_negative_fixtures_fail_package_generation() -> None:
    provider = FixtureProvider(collection="negative")
    topics = await provider.list_topics()
    assert len(topics) == 10
    for topic in topics:
        snapshot = normalize_materials(await provider.load(topic.id)).snapshot
        with pytest.raises(InsufficientMaterials):
            generate_package(snapshot)
