import json
import socket
from collections import Counter
from pathlib import Path

import pytest

from backend.app.domain.models.generation_materials import (
    EntityValue,
    MaterialsProvider,
)
from backend.app.infrastructure.files.fixture_provider import (
    FIXTURE_DIR,
    FixtureProvider,
)
from backend.app.shared.exceptions import NotFoundError, ValidationError


async def test_provider_loads_three_topics() -> None:
    provider: MaterialsProvider = FixtureProvider()
    topics = await provider.list_topics()
    assert {topic.category for topic in topics} == {"person", "culture", "cinema"}
    for topic in topics:
        bundle = await provider.load(topic.id)
        assert bundle.topic == topic
        assert 35 <= len(bundle.facts) <= 50
        assert len({image.entity_id for image in bundle.images}) >= 3
        assert bundle.origin.kind == "synthetic"
        assert {fact.value.kind for fact in bundle.facts} == {
            "entity",
            "date",
            "quantity",
            "text",
        }
        assert {context.cardinality for context in bundle.properties} == {
            "single",
            "multiple",
        }


async def test_reproducible_snapshots() -> None:
    first = await FixtureProvider().load("synthetic:biography")
    second = await FixtureProvider().load("synthetic:biography")
    assert first == second
    assert first is not second
    ids = [fact.id for fact in first.facts]
    assert len(ids) == len(set(ids))
    assert all(fact.id.startswith("synthetic:") for fact in first.facts)


async def test_load_without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def prohibit(*args: object, **kwargs: object) -> None:
        pytest.fail("FixtureProvider attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", prohibit)
    monkeypatch.setattr(socket.socket, "connect_ex", prohibit)
    monkeypatch.setattr(socket, "getaddrinfo", prohibit)
    provider = FixtureProvider()
    for topic in await provider.list_topics():
        await provider.load(topic.id)


async def test_missing_topic_and_file(tmp_path: Path) -> None:
    (tmp_path / "topics").mkdir()
    with pytest.raises(NotFoundError):
        await FixtureProvider(tmp_path).load("synthetic:biography")
    with pytest.raises(NotFoundError):
        await FixtureProvider(tmp_path).load("../biography")


@pytest.mark.parametrize("text", ["{", "[]", '{"topic": 1}'])
async def test_reject_invalid_json_or_schema(tmp_path: Path, text: str) -> None:
    directory = tmp_path / "topics"
    directory.mkdir()
    (directory / "biography.json").write_text(text, encoding="utf8")
    with pytest.raises(ValidationError):
        await FixtureProvider(tmp_path).load("synthetic:biography")


async def test_provenance_and_evidence() -> None:
    provider = FixtureProvider()
    for topic in await provider.list_topics():
        bundle = await provider.load(topic.id)
        entities = {entity.id: entity for entity in bundle.entities}
        evidence = {item.id: item for item in bundle.evidence}
        assert len(evidence) == len(bundle.evidence)
        assert topic.root_entity_id in entities
        assert all(item.locator.startswith("synthetic:") for item in bundle.evidence)
        assert all(entity.aliases for entity in bundle.entities)
        for fact in bundle.facts:
            assert fact.subject_id in entities
            assert fact.subject_revision == entities[fact.subject_id].revision
            assert fact.evidence_ids
            assert all(
                evidence[key].subject_id == fact.subject_id for key in fact.evidence_ids
            )
            if isinstance(fact.value, EntityValue):
                assert fact.value.entity_id in entities
        for pool in bundle.pools:
            assert len(set(pool.entity_ids)) >= 4
            assert all(
                entities[key].entity_type == pool.entity_type for key in pool.entity_ids
            )
        for image in bundle.images:
            assert image.entity_id in entities
            assert image.evidence_ids
            assert all(
                evidence[key].subject_id == image.entity_id
                for key in image.evidence_ids
            )
            assert image.entity_id == topic.root_entity_id or any(
                fact.subject_id == topic.root_entity_id
                and isinstance(fact.value, EntityValue)
                and fact.value.entity_id == image.entity_id
                for fact in bundle.facts
            )


@pytest.mark.parametrize(
    ("field", "value"),
    [("kind", "real"), ("provider", "wikimedia")],
)
async def test_reject_false_origin(tmp_path: Path, field: str, value: str) -> None:
    source = FIXTURE_DIR / "topics" / "biography.json"
    data = json.loads(source.read_text(encoding="utf8"))
    data["origin"][field] = value
    target = tmp_path / "topics"
    target.mkdir()
    (target / source.name).write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValidationError):
        await FixtureProvider(tmp_path).load("synthetic:biography")


async def test_negative_datasets_load_separately() -> None:
    provider = FixtureProvider(collection="negative")
    topics = await provider.list_topics()
    expected = {
        "insufficient-facts",
        "no-images",
        "insufficient-alternatives",
        "duplicate-claims",
        "multiple-values",
        "conflicting-values",
        "missing-evidence",
        "revision-mismatch",
        "ambiguous-aliases",
        "image-entity-mismatch",
    }
    assert {topic.id.removeprefix("synthetic:") for topic in topics} == expected
    for topic in topics:
        bundle = await provider.load(topic.id)
        assert bundle.origin.kind == "synthetic"
        assert bundle.topic == topic


async def test_sparse_materials_are_preserved() -> None:
    provider = FixtureProvider(collection="negative")
    assert len((await provider.load("synthetic:insufficient-facts")).facts) == 2
    assert not (await provider.load("synthetic:no-images")).images
    bundle = await provider.load("synthetic:insufficient-alternatives")
    assert all(len(pool.entity_ids) < 4 for pool in bundle.pools)


async def test_duplicate_and_multiple_claims_are_preserved() -> None:
    provider = FixtureProvider(collection="negative")
    bundle = await provider.load("synthetic:duplicate-claims")
    keys = [(fact.subject_id, fact.property_id, fact.value) for fact in bundle.facts]
    assert max(Counter(keys).values()) == 2
    bundle = await provider.load("synthetic:multiple-values")
    groups = Counter((fact.subject_id, fact.property_id) for fact in bundle.facts)
    assert any(
        prop.cardinality == "multiple" and groups[prop.subject_id, prop.property_id] > 1
        for prop in bundle.properties
    )


async def test_conflicting_single_values_are_preserved() -> None:
    bundle = await FixtureProvider(collection="negative").load(
        "synthetic:conflicting-values"
    )
    first = bundle.facts[0]
    assert any(
        prop.cardinality == "single"
        and prop.subject_id == first.subject_id
        and prop.property_id == first.property_id
        for prop in bundle.properties
    )
    assert any(
        fact.subject_id == first.subject_id
        and fact.property_id == first.property_id
        and fact.value != first.value
        for fact in bundle.facts
    )


async def test_invalid_evidence_links_are_preserved() -> None:
    provider = FixtureProvider(collection="negative")
    missing = await provider.load("synthetic:missing-evidence")
    evidence = {item.id for item in missing.evidence}
    assert any(not fact.evidence_ids for fact in missing.facts)
    assert any(
        key not in evidence for fact in missing.facts for key in fact.evidence_ids
    )
    revisions = await provider.load("synthetic:revision-mismatch")
    entities = {entity.id: entity for entity in revisions.entities}
    assert any(
        fact.subject_revision != entities[fact.subject_id].revision
        for fact in revisions.facts
    )
    images = await provider.load("synthetic:image-entity-mismatch")
    subjects = {item.id: item.subject_id for item in images.evidence}
    assert any(
        subjects[key] != image.entity_id
        for image in images.images
        for key in image.evidence_ids
    )


async def test_ambiguous_aliases_are_preserved() -> None:
    bundle = await FixtureProvider(collection="negative").load(
        "synthetic:ambiguous-aliases"
    )
    aliases = Counter(
        alias.casefold() for entity in bundle.entities for alias in entity.aliases
    )
    assert max(aliases.values()) == 2


@pytest.mark.parametrize(
    "defect",
    ["unknown-field", "bad-date", "duplicate-id", "external-evidence", "reference"],
)
async def test_reject_invalid_structure(tmp_path: Path, defect: str) -> None:
    source = FIXTURE_DIR / "topics" / "biography.json"
    data = json.loads(source.read_text(encoding="utf8"))
    if defect == "unknown-field":
        data["questions"] = []
    elif defect == "bad-date":
        data["facts"][0]["value"]["value"] = "1842-02-30"
    elif defect == "duplicate-id":
        data["facts"][1]["id"] = data["facts"][0]["id"]
    elif defect == "reference":
        data["evidence"][0]["references"] = [{"url": "https://example.invalid"}]
    else:
        data["evidence"][0]["locator"] = "https://example.invalid/evidence"
    target = tmp_path / "topics"
    target.mkdir()
    (target / source.name).write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValidationError):
        await FixtureProvider(tmp_path).load("synthetic:biography")


@pytest.mark.parametrize("defect", ["missing", "checksum", "path"])
async def test_reject_invalid_image_file(tmp_path: Path, defect: str) -> None:
    source = FIXTURE_DIR / "topics" / "biography.json"
    data = json.loads(source.read_text(encoding="utf8"))
    image = data["images"][0]
    data["images"] = [image]
    target = tmp_path / "topics"
    target.mkdir()
    media = tmp_path / "media"
    media.mkdir()
    if defect == "checksum":
        (media / image["resource"]).write_bytes(b"invalid image")
    elif defect == "path":
        image["resource"] = "../outside.png"
    (target / source.name).write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValidationError):
        await FixtureProvider(tmp_path).load("synthetic:biography")
