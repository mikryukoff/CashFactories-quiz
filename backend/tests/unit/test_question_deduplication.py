from dataclasses import replace

from backend.app.domain.image_generation import generate_image_candidates
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.question_deduplication import deduplicate_candidates
from backend.app.domain.text_generation import generate_text_candidates
from backend.app.infrastructure.files.fixture_provider import FixtureProvider


async def test_same_fact_with_changed_wording_id_and_option_order() -> None:
    snapshot = normalize_materials(
        await FixtureProvider().load("synthetic:biography")
    ).snapshot
    candidate = generate_text_candidates(snapshot).candidates[0]
    duplicate = replace(
        candidate,
        id="other-id",
        text="Другая формулировка",
        options=tuple(reversed(candidate.options)),
    )
    assert len(deduplicate_candidates((candidate, duplicate))) == 1
    assert deduplicate_candidates((duplicate, candidate)) == deduplicate_candidates(
        (candidate, duplicate)
    )


async def test_same_prompt_and_different_fact() -> None:
    snapshot = normalize_materials(
        await FixtureProvider().load("synthetic:biography")
    ).snapshot
    first, second, *_ = generate_text_candidates(snapshot).candidates
    repeated = replace(second, text=first.text.upper() + "?!")
    assert len(deduplicate_candidates((first, repeated))) == 1


async def test_image_identity_duplicates_and_distinct_images() -> None:
    snapshot = normalize_materials(
        await FixtureProvider().load("synthetic:biography")
    ).snapshot
    candidates = generate_image_candidates(snapshot).candidates
    first = candidates[0]
    assert first.image is not None
    another_image = replace(
        first.image,
        source=replace(first.image.source, id="another-image", sha256="a" * 64),
    )
    repeated = replace(
        first,
        id="other-id",
        image=another_image,
        image_source_id=another_image.source.id,
    )
    assert len(deduplicate_candidates((*candidates, repeated))) == 3
