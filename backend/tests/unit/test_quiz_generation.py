import json
from collections import Counter

import pytest

from backend.app.domain.enums import QuestionType
from backend.app.domain.image_generation import generate_image_candidates
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.question_deduplication import knowledge_key, prompt_key
from backend.app.domain.quiz_generation import (
    InsufficientMaterials,
    compose_package,
    generate_package,
)
from backend.app.domain.text_generation import generate_text_candidates
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from tools.check_generation import diagnose


@pytest.mark.parametrize("slug", ["biography", "culture", "cinema"])
@pytest.mark.parametrize("seed", [7, 42, 97])
async def test_five_distinct_balanced_quizzes(slug: str, seed: int) -> None:
    snapshot = normalize_materials(
        await FixtureProvider().load(f"synthetic:{slug}")
    ).snapshot
    package = generate_package(snapshot, seed=seed)
    questions = tuple(q for quiz in package.quizzes for q in quiz.questions)
    assert [quiz.variant for quiz in package.quizzes] == list(range(1, 6))
    assert all(len(quiz.questions) == 5 for quiz in package.quizzes)
    assert len({knowledge_key(q) for q in questions}) == 25
    assert len({prompt_key(q) for q in questions}) == 25
    assert len({q.id for q in questions}) == 25
    assert Counter(q.type for q in questions) == {
        QuestionType.MULTIPLE_CHOICE: 22,
        QuestionType.IMAGE_GUESS: 3,
    }
    assert (
        sum(
            any(q.type == QuestionType.IMAGE_GUESS for q in quiz.questions)
            for quiz in package.quizzes
        )
        == 3
    )
    assert {q.difficulty for q in questions} == {1, 2, 3}
    assert all(
        len({q.difficulty for q in quiz.questions}) >= 2 for quiz in package.quizzes
    )
    assert generate_package(snapshot, seed=seed) == package


async def test_composition_is_order_independent() -> None:
    snapshot = normalize_materials(
        await FixtureProvider().load("synthetic:cinema")
    ).snapshot
    candidates = (
        *generate_text_candidates(snapshot).candidates,
        *generate_image_candidates(snapshot).candidates,
    )
    package = compose_package(snapshot.topic.id, candidates)
    assert compose_package(snapshot.topic.id, tuple(reversed(candidates))) == package
    assert compose_package(snapshot.topic.id, candidates, seed=7) != package


async def test_insufficient_materials_cannot_be_padded_with_duplicates() -> None:
    snapshot = normalize_materials(
        await FixtureProvider(collection="negative").load(
            "synthetic:insufficient-facts"
        )
    ).snapshot
    with pytest.raises(InsufficientMaterials, match="available:"):
        generate_package(snapshot)
    candidate = generate_text_candidates(snapshot).candidates[0]
    with pytest.raises(InsufficientMaterials) as error:
        compose_package(snapshot.topic.id, (candidate,) * 25)
    assert error.value.text_count == 1
    assert error.value.image_count == 0


async def test_enough_text_without_images_is_insufficient() -> None:
    snapshot = normalize_materials(
        await FixtureProvider().load("synthetic:biography")
    ).snapshot
    with pytest.raises(InsufficientMaterials) as error:
        compose_package(
            snapshot.topic.id, generate_text_candidates(snapshot).candidates
        )
    assert error.value.text_count >= 25
    assert error.value.image_count == 0


async def test_package_diagnostic(capsys: pytest.CaptureFixture[str]) -> None:
    await diagnose(
        FixtureProvider(), seed=42, topic_id="synthetic:biography", mechanic="package"
    )
    result = json.loads(capsys.readouterr().out)
    package = result["package"]
    assert package["status"] == "validated"
    selected_ids = [
        question_id
        for quiz in package["quizzes"]
        for question_id in quiz["question_ids"]
    ]
    assert len(set(selected_ids)) == len(selected_ids) == 25
    assert set(selected_ids) <= {candidate["id"] for candidate in result["candidates"]}
    await diagnose(
        FixtureProvider(collection="negative"),
        seed=42,
        topic_id="synthetic:no-images",
        mechanic="package",
    )
    result = json.loads(capsys.readouterr().out)
    assert result["package"]["status"] == "insufficient_materials"
    assert result["package"]["image_count"] == 0
