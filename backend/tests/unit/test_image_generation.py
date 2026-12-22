import json
import random
import socket
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from backend.app.domain.enums import Difficulty, QuestionType, SourceType
from backend.app.domain.image_generation import generate_image_candidates
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import (
    EntityValue,
    Qualifier,
    TextValue,
)
from backend.app.domain.models.material_values import name_key, value_key
from backend.app.domain.models.normalized_materials import (
    NormalizedImage,
    NormalizedSnapshot,
)
from backend.app.domain.models.question_candidate import ImageGenerationResult
from backend.app.domain.text_generation import generate_text_candidates
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from tools.check_generation import candidate_payload, diagnose, encode_value


async def snapshot_for(slug: str, *, negative: bool = False) -> NormalizedSnapshot:
    provider = FixtureProvider(collection="negative" if negative else "topics")
    return normalize_materials(await provider.load(f"synthetic:{slug}")).snapshot


@pytest.fixture
async def biography() -> NormalizedSnapshot:
    return await snapshot_for("biography")


def codes(result: ImageGenerationResult) -> set[str]:
    return {issue.code for issue in result.report.issues}


def one_image(snapshot: NormalizedSnapshot, **changes: object) -> NormalizedSnapshot:
    image = snapshot.images[0]
    return replace(
        snapshot, images=(replace(image, source=replace(image.source, **changes)),)
    )


def evidence_change(
    snapshot: NormalizedSnapshot, **changes: object
) -> NormalizedSnapshot:
    image = snapshot.images[0]
    key = image.source.evidence_ids[0]
    return replace(
        snapshot,
        images=(image,),
        evidence=tuple(
            replace(item, **changes) if item.id == key else item
            for item in snapshot.evidence
        ),
    )


@pytest.mark.parametrize(
    ("slug", "entity_type", "text_count", "difficulty"),
    [
        ("biography", "instrument", 28, (0, 0, 3)),
        ("culture", "artwork", 27, (1, 2, 0)),
        ("cinema", "prop", 31, (0, 0, 3)),
    ],
)
async def test_main_visual_candidates_and_evidence(
    slug: str,
    entity_type: str,
    text_count: int,
    difficulty: tuple[int, int, int],
) -> None:
    snapshot = await snapshot_for(slug)
    result = generate_image_candidates(snapshot)
    assert result.report.considered_images == 3
    assert result.report.unique_image_entities == 3
    assert result.report.generated_candidates == 3
    assert result.report.rejected_images == 0
    assert not result.report.issues
    assert dict(result.report.by_entity_type)[entity_type] == 3
    assert tuple(count for _, count in result.report.by_difficulty) == difficulty
    assert len(generate_text_candidates(snapshot).candidates) == text_count
    entities = {item.id: item for item in snapshot.entities}
    images = {item.source.id: item for item in snapshot.images}
    evidence = {item.id: item for item in snapshot.evidence}
    pools = {pool.id: pool for pool in snapshot.pools}
    for candidate in result.candidates:
        assert candidate.type == QuestionType.IMAGE_GUESS
        assert candidate.fact is None
        assert candidate.origin == snapshot.origin
        assert candidate.image_source_id in images
        assert candidate.image == images[candidate.image_source_id]
        assert candidate.image is not None
        source = candidate.image.source
        entity = entities[source.entity_id]
        assert candidate.subject_id == entity.id
        assert candidate.correct_value == EntityValue("entity", entity.id)
        assert candidate.semantic_goal.property_id == "image_identity"
        assert candidate.semantic_goal.answer_key == value_key(candidate.correct_value)
        assert candidate.semantic_goal.context_entity_ids == (
            snapshot.topic.root_entity_id,
        )
        assert candidate.semantic_goal.evidence_ids == candidate.evidence_ids
        assert candidate.image.source.entity_revision == entity.revision
        assert source.author and source.license and source.resource
        assert candidate.difficulty in Difficulty
        assert candidate.text.endswith("?")
        assert "фотограф" not in candidate.text.casefold()
        assert name_key(entity.label) not in name_key(candidate.text)
        assert all(
            name_key(alias) not in name_key(candidate.text) for alias in entity.aliases
        )
        assert candidate.explanation
        assert len(candidate.options) == 4
        assert len({option.id for option in candidate.options}) == 4
        assert len({option.comparison_key for option in candidate.options}) == 4
        assert len({name_key(option.text) for option in candidate.options}) == 4
        correct = next(
            o for o in candidate.options if o.id == candidate.correct_option_id
        )
        assert correct.provenance.method == "image"
        assert set(source.evidence_ids) | set(entity.evidence_ids) == set(
            correct.provenance.evidence_ids
        )
        assert all(
            evidence[key].source_type == SourceType.IMAGE
            and evidence[key].subject_id == entity.id
            for key in source.evidence_ids
        )
        assert set(candidate.evidence_ids) <= evidence.keys()
        for option in candidate.options:
            assert isinstance(option.value, EntityValue)
            assert entities[option.value.entity_id].entity_type == entity_type
            assert option.comparison_key == value_key(option.value)
            if option.id != candidate.correct_option_id:
                assert option.value.entity_id != entity.id
                assert option.provenance.method == "entity_pool"
                assert option.provenance.evidence_ids
                assert any(
                    {entity.id, option.value.entity_id} <= set(pools[key].entity_ids)
                    for key in option.provenance.pool_ids
                )
        current = snapshot.topic.root_entity_id
        for edge in candidate.relation_path:
            assert edge.subject_id == current and edge in snapshot.relations
            assert set(edge.fact.evidence_ids) <= set(candidate.evidence_ids)
            current = edge.target_id
        assert current == source.entity_id


@pytest.mark.parametrize(
    ("slug", "text_count", "image_count"),
    [
        ("insufficient-facts", 2, 0),
        ("no-images", 2, 0),
        ("insufficient-alternatives", 1, 0),
        ("duplicate-claims", 2, 3),
        ("multiple-values", 2, 3),
        ("conflicting-values", 1, 3),
        ("missing-evidence", 0, 3),
        ("revision-mismatch", 1, 3),
        ("ambiguous-aliases", 2, 3),
        ("image-entity-mismatch", 2, 2),
    ],
)
async def test_existing_negative_datasets(
    slug: str, text_count: int, image_count: int
) -> None:
    snapshot = await snapshot_for(slug, negative=True)
    images = generate_image_candidates(snapshot)
    assert len(images.candidates) == image_count
    assert len(generate_text_candidates(snapshot).candidates) == text_count
    assert all(candidate.image in snapshot.images for candidate in images.candidates)
    if slug == "insufficient-alternatives":
        assert codes(images) == {"insufficient_distractors"}
        assert images.report.rejected_images == 3
    elif slug in ("no-images", "insufficient-facts"):
        assert images.report.considered_images == 0
        assert "no_usable_images" in codes(images)


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("evidence_ids", (), "missing_image_evidence"),
        (
            "evidence_ids",
            ("synthetic:biography/evidence/missing",),
            "missing_image_evidence",
        ),
        ("entity_id", "synthetic:biography/entity/missing", "image_entity_mismatch"),
        ("entity_revision", "r0", "revision_mismatch"),
        ("author", "", "missing_attribution"),
        ("license", "", "missing_attribution"),
        ("resource", "", "invalid_image_metadata"),
        ("sha256", "no-hash", "invalid_image_metadata"),
        ("mime", "", "invalid_image_metadata"),
        ("width", 0, "invalid_image_metadata"),
        ("id", "synthetic:cinema/image/foreign", "origin_mismatch"),
    ],
)
def test_invalid_image_metadata_rejected(
    biography: NormalizedSnapshot,
    field: str,
    value: object,
    reason: str,
) -> None:
    result = generate_image_candidates(one_image(biography, **{field: value}))
    assert result.report.rejected_images == 1
    assert not result.candidates
    assert reason in codes(result)


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("subject_id", "synthetic:biography/entity/map", "image_entity_mismatch"),
        ("revision", "r0", "revision_mismatch"),
        ("source_type", SourceType.ARTICLE, "image_evidence_type_mismatch"),
        ("excerpt", "...", "missing_image_evidence"),
        ("locator", "synthetic:cinema.json#foreign", "origin_mismatch"),
    ],
)
def test_image_evidence_must_match(
    biography: NormalizedSnapshot,
    field: str,
    value: object,
    reason: str,
) -> None:
    result = generate_image_candidates(evidence_change(biography, **{field: value}))
    assert not result.candidates
    assert codes(result) == {reason}


def test_missing_entity_identity_evidence(biography: NormalizedSnapshot) -> None:
    image = biography.images[0]
    entity_id = image.source.entity_id
    changed = replace(
        biography,
        images=(image,),
        entities=tuple(
            replace(entity, evidence_ids=()) if entity.id == entity_id else entity
            for entity in biography.entities
        ),
    )
    result = generate_image_candidates(changed)
    assert not result.candidates
    assert codes(result) == {"missing_entity_evidence"}


def test_invalid_origin(biography: NormalizedSnapshot) -> None:
    changed = replace(
        biography, origin=replace(biography.origin, dataset_id="synthetic:foreign")
    )
    result = generate_image_candidates(changed)
    assert not result.candidates
    assert codes(result) == {"origin_mismatch"}


def test_unreachable_and_broken_paths(biography: NormalizedSnapshot) -> None:
    image = biography.images[0]
    selected = replace(biography, images=(image,))
    result = generate_image_candidates(
        replace(
            selected,
            reachable_entity_ids=tuple(
                key
                for key in selected.reachable_entity_ids
                if key != image.source.entity_id
            ),
        )
    )
    assert not result.candidates and codes(result) == {"missing_relation_path"}
    result = generate_image_candidates(replace(selected, relations=()))
    assert not result.candidates and codes(result) == {"missing_relation_path"}
    edge = next(
        edge for edge in biography.relations if edge.target_id == image.source.entity_id
    )
    broken = replace(
        selected, relations=(replace(edge, target_id=biography.topic.root_entity_id),)
    )
    assert codes(generate_image_candidates(broken)) == {"missing_relation_path"}
    missing = replace(
        selected,
        evidence=tuple(
            proof
            for proof in selected.evidence
            if proof.id not in edge.fact.evidence_ids
        ),
    )
    assert codes(generate_image_candidates(missing)) == {"missing_relation_path"}


def test_unsupported_entity_type(biography: NormalizedSnapshot) -> None:
    image = biography.images[0]
    changed = replace(
        biography,
        images=(image,),
        entities=tuple(
            replace(entity, entity_type="person")
            if entity.id == image.source.entity_id
            else entity
            for entity in biography.entities
        ),
    )
    assert codes(generate_image_candidates(changed)) == {
        "unsupported_image_entity_type"
    }


def test_ambiguous_image_context(biography: NormalizedSnapshot) -> None:
    image = biography.images[0]
    qualifier = Qualifier("unverified_context", TextValue("text", "context"))
    result = generate_image_candidates(
        replace(biography, images=(replace(image, qualifiers=(qualifier,)),))
    )
    assert not result.candidates and codes(result) == {"ambiguous_image_context"}
    other = biography.images[1]
    result = generate_image_candidates(
        replace(
            biography,
            images=(
                image,
                replace(
                    other, source=replace(other.source, sha256=image.source.sha256)
                ),
            ),
        )
    )
    assert result.report.rejected_images == 2
    assert codes(result) == {"ambiguous_image_context"}


def test_alias_collisions_and_insufficient_options(
    biography: NormalizedSnapshot,
) -> None:
    image = biography.images[0]
    entity = next(e for e in biography.entities if e.id == image.source.entity_id)
    other = next(
        e
        for e in biography.entities
        if e.entity_type == entity.entity_type and e.id != entity.id
    )
    changed = replace(
        biography,
        images=(image,),
        entities=tuple(
            replace(e, aliases=(*e.aliases, entity.label)) if e.id == other.id else e
            for e in biography.entities
        ),
    )
    assert codes(generate_image_candidates(changed)) == {"conflicting_option_names"}
    pool = next(
        pool for pool in biography.pools if pool.entity_type == entity.entity_type
    )
    changed = replace(
        biography,
        images=(image,),
        pools=(replace(pool, entity_ids=(entity.id, other.id)),),
    )
    result = generate_image_candidates(changed)
    assert not result.candidates and codes(result) == {"insufficient_distractors"}


def test_ambiguous_wrong_entity_excluded(biography: NormalizedSnapshot) -> None:
    image = biography.images[0]
    wrong = next(
        e
        for e in biography.entities
        if e.entity_type == "instrument" and e.id != image.source.entity_id
    )
    outside = next(e for e in biography.entities if e.entity_type == "city")
    changed = replace(
        biography,
        images=(image,),
        entities=tuple(
            replace(e, aliases=(*e.aliases, wrong.label)) if e.id == outside.id else e
            for e in biography.entities
        ),
    )
    result = generate_image_candidates(changed)
    assert len(result.candidates) == 1
    assert all(
        option.value != EntityValue("entity", wrong.id)
        for option in result.candidates[0].options
    )


def test_multiple_images_same_subject_same_semantic_goal(
    biography: NormalizedSnapshot,
) -> None:
    image = biography.images[0]
    proof = next(e for e in biography.evidence if e.id == image.source.evidence_ids[0])
    identifier = proof.id + "-second"
    extra_proof = replace(
        proof, id=identifier, locator=f"synthetic:biography.json#{identifier}"
    )
    second = NormalizedImage(
        replace(
            image.source,
            id=image.source.id + "-second",
            resource="test-second.png",
            sha256="a" * 64,
            evidence_ids=(identifier,),
        ),
        (),
    )
    changed = replace(
        biography, images=(image, second), evidence=(*biography.evidence, extra_proof)
    )
    result = generate_image_candidates(changed)
    assert len(result.candidates) == 2
    first, last = result.candidates
    assert first.id != last.id and first.image_source_id != last.image_source_id
    assert first.semantic_goal == last.semantic_goal
    assert first.semantic_goal.evidence_ids != last.semantic_goal.evidence_ids
    assert result.report.unique_image_entities == 1
    assert first.correct_value == last.correct_value


def test_model_requires_matching_image_and_correct_entity(
    biography: NormalizedSnapshot,
) -> None:
    candidate = generate_image_candidates(biography).candidates[0]
    with pytest.raises(ValueError, match="material image"):
        replace(candidate, image_source_id="wrong")
    with pytest.raises(ValueError, match="semantic goal"):
        replace(
            candidate,
            correct_option_id=next(
                option.id
                for option in candidate.options
                if option.id != candidate.correct_option_id
            ),
        )


def test_visual_reproducibility_and_input_order(biography: NormalizedSnapshot) -> None:
    state = random.getstate()
    first = generate_image_candidates(biography, seed=42)
    assert first == generate_image_candidates(biography, seed=42)
    reordered = replace(
        biography,
        entities=tuple(reversed(biography.entities)),
        evidence=tuple(reversed(biography.evidence)),
        groups=tuple(reversed(biography.groups)),
        relations=tuple(reversed(biography.relations)),
        images=tuple(reversed(biography.images)),
        pools=tuple(reversed(biography.pools)),
        names=tuple(reversed(biography.names)),
    )
    assert first == generate_image_candidates(reordered, seed=42)
    other = generate_image_candidates(biography, seed=7)
    assert [
        (c.id, c.correct_option_id, c.correct_value, c.semantic_goal)
        for c in first.candidates
    ] == [
        (c.id, c.correct_option_id, c.correct_value, c.semantic_goal)
        for c in other.candidates
    ]
    assert any(
        a.options != b.options
        for a, b in zip(first.candidates, other.candidates, strict=True)
    )
    assert random.getstate() == state
    with pytest.raises(FrozenInstanceError):
        first.candidates[0].image_source_id = "mutated"


def test_visual_generation_is_io_free_and_immutable(
    biography: NormalizedSnapshot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = generate_image_candidates(biography)
    original = repr(biography)

    def forbid(*args: object, **kwargs: object) -> None:
        pytest.fail("Domain generation attempted I/O")

    monkeypatch.setattr(socket.socket, "connect", forbid)
    monkeypatch.setattr(socket, "getaddrinfo", forbid)
    monkeypatch.setattr(Path, "open", forbid)
    monkeypatch.setattr("builtins.open", forbid)
    assert generate_image_candidates(biography) == expected
    assert repr(biography) == original


def test_candidate_payload_both_mechanics(biography: NormalizedSnapshot) -> None:
    text = generate_text_candidates(biography).candidates[0]
    visual = generate_image_candidates(biography).candidates[0]
    text_payload = json.loads(json.dumps(candidate_payload(text), default=encode_value))
    visual_payload = json.loads(
        json.dumps(candidate_payload(visual), default=encode_value)
    )
    assert text_payload["type"] == "multiple_choice"
    assert "image_source_id" not in text_payload
    assert "evidence_ids" not in text_payload["semantic_goal"]
    assert visual_payload["type"] == "image_guess"
    assert visual_payload["fact"] is None
    assert visual.image is not None
    source = visual.image.source
    assert visual_payload["image_source_id"] == source.id
    for key in (
        "resource",
        "sha256",
        "mime",
        "width",
        "height",
        "author",
        "license",
        "entity_id",
    ):
        assert visual_payload[key] == getattr(source, key)
    assert visual_payload["image_evidence_ids"] == list(source.evidence_ids)
    assert visual_payload["entity_evidence_ids"]
    assert visual_payload["semantic_goal"]["evidence_ids"]


async def test_cli_combines_both_mechanics(capsys: pytest.CaptureFixture[str]) -> None:
    provider = FixtureProvider()
    for mechanic in ("text", "image", "all"):
        await diagnose(
            provider, seed=42, topic_id="synthetic:biography", mechanic=mechanic
        )
        payload = json.loads(capsys.readouterr().out)
        if mechanic == "text":
            text = payload["candidates"]
            assert len(text) == 28
        elif mechanic == "image":
            images = payload["candidates"]
            assert len(images) == 3
        else:
            assert payload["candidates"] == text + images
            assert payload["generation"]["total_candidates"] == 31
            assert payload["generation"]["text"]["generated_candidates"] == 28
            assert payload["generation"]["image"]["generated_candidates"] == 3
