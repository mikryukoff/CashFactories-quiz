from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal, localcontext

import pytest

from backend.app.domain.enums import SourceType
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import (
    DateValue,
    EntityPool,
    EntityValue,
    MaterialEntity,
    MaterialEvidence,
    MaterialFact,
    MaterialOrigin,
    MaterialsBundle,
    MaterialTopic,
    PropertyContext,
    Qualifier,
    QuantityValue,
    TextValue,
)
from backend.app.domain.models.material_properties import (
    PropertyMapping,
    PropertyRule,
    QualifierRule,
    fixture_property_mapping,
)
from backend.app.domain.models.material_values import canonical_amount, dates_overlap
from backend.app.domain.models.normalized_materials import NormalizationResult
from backend.app.infrastructure.files.fixture_provider import FixtureProvider


def codes(result: NormalizationResult) -> set[str]:
    return {issue.code for issue in result.report.issues}


def pick(bundle: MaterialsBundle, property_name: str) -> MaterialFact:
    return next(
        fact
        for fact in bundle.facts
        if fact.property_id == bundle.origin.dataset_id + "/property/" + property_name
    )


def change_fact(bundle: MaterialsBundle, fact: MaterialFact) -> MaterialsBundle:
    return replace(
        bundle,
        facts=tuple(
            fact if original.id == fact.id else original for original in bundle.facts
        ),
    )


def append_fact(bundle: MaterialsBundle, fact: MaterialFact) -> MaterialsBundle:
    return replace(bundle, facts=(*bundle.facts, fact))


def usable_ids(result: NormalizationResult) -> set[str]:
    return {key for fact in result.snapshot.facts for key in fact.source_fact_ids}


@pytest.fixture
async def biography() -> MaterialsBundle:
    return await FixtureProvider().load("synthetic:biography")


@pytest.mark.parametrize(
    ("slug", "count"),
    [
        ("biography", 42),
        ("culture", 41),
        ("cinema", 42),
    ],
)
async def test_normalizes_main_topics(slug: str, count: int) -> None:
    bundle = await FixtureProvider().load(f"synthetic:{slug}")
    result = normalize_materials(bundle)
    assert result.report.usable_facts == count
    assert not result.report.issues
    assert result.report.rejected_facts == 0
    assert result.report.usable_images == 3
    assert result.snapshot.origin == bundle.origin
    assert result.snapshot.schema_version == bundle.schema_version
    assert result.snapshot.topic == bundle.topic
    assert all(
        not fact.property_id.startswith("synthetic:") for fact in result.snapshot.facts
    )
    assert all(fact.source_property_ids for fact in result.snapshot.facts)
    assert any(fact.property_id == "birth_date" for fact in result.snapshot.facts)
    assert all(
        edge.fact.evidence_ids and edge.fact.source_fact_ids
        for edge in result.snapshot.relations
    )


@pytest.mark.parametrize(
    ("slug", "usable", "merged", "rejected", "images", "reason"),
    [
        ("insufficient-facts", 2, 0, 0, 0, "limited_facts"),
        ("no-images", 8, 0, 0, 0, "no_usable_images"),
        ("insufficient-alternatives", 8, 0, 0, 3, "insufficient_pool"),
        ("duplicate-claims", 8, 1, 0, 3, "duplicate_fact"),
        ("multiple-values", 8, 0, 0, 3, "limited_facts"),
        ("conflicting-values", 7, 0, 2, 3, "single_value_conflict"),
        ("missing-evidence", 6, 0, 2, 3, "missing_evidence"),
        ("revision-mismatch", 7, 0, 1, 3, "revision_mismatch"),
        ("ambiguous-aliases", 8, 0, 0, 3, "alias_collision"),
        ("image-entity-mismatch", 8, 0, 0, 2, "evidence_subject_mismatch"),
    ],
)
async def test_negative_fixtures(
    slug: str,
    usable: int,
    merged: int,
    rejected: int,
    images: int,
    reason: str,
) -> None:
    bundle = await FixtureProvider(collection="negative").load(f"synthetic:{slug}")
    result = normalize_materials(bundle)
    assert result.report.usable_facts == usable
    assert result.report.merged_duplicates == merged
    assert result.report.rejected_facts == rejected
    assert result.report.usable_images == images
    assert result.report.rejected_images == len(bundle.images) - images
    assert reason in codes(result)
    assert usable + merged + rejected == len(bundle.facts)


async def test_duplicate_keeps_all_sources_and_evidence(
    biography: MaterialsBundle,
) -> None:
    fact = pick(biography, "birth")
    evidence = next(
        item for item in biography.evidence if item.id == fact.evidence_ids[0]
    )
    extra_id = evidence.id + "-additional"
    extra = replace(
        evidence, id=extra_id, locator=f"synthetic:biography.json#{extra_id}"
    )
    duplicate = replace(fact, id=fact.id + "-duplicate", evidence_ids=(extra_id,))
    bundle = append_fact(
        replace(biography, evidence=(*biography.evidence, extra)), duplicate
    )
    result = normalize_materials(bundle)
    merged = next(
        item for item in result.snapshot.facts if fact.id in item.source_fact_ids
    )
    assert set(merged.source_fact_ids) == {fact.id, duplicate.id}
    assert set(merged.evidence_ids) == {evidence.id, extra.id}
    assert result.report.merged_duplicates == 1


async def test_multivalued_groups_keep_values() -> None:
    bundle = await FixtureProvider(collection="negative").load(
        "synthetic:multiple-values"
    )
    result = normalize_materials(bundle)
    groups = {g.property_id: g for g in result.snapshot.groups}
    assert groups["occupation"].cardinality == "multiple"
    assert len(groups["occupation"].facts) == 2
    assert len(groups["created_instrument"].facts) == 3
    assert groups["occupation"].status == "usable"


async def test_conflict_preserves_sources_but_excludes_both() -> None:
    bundle = await FixtureProvider(collection="negative").load(
        "synthetic:conflicting-values"
    )
    result = normalize_materials(bundle)
    group = next(g for g in result.snapshot.groups if g.property_id == "birth_date")
    assert group.status == "conflicting"
    assert len(group.facts) == 2
    assert not usable_ids(result).intersection(
        key for fact in group.facts for key in fact.source_fact_ids
    )


async def test_alias_collision_does_not_merge_entities() -> None:
    bundle = await FixtureProvider(collection="negative").load(
        "synthetic:ambiguous-aliases"
    )
    result = normalize_materials(bundle)
    collision = result.snapshot.alias_collisions[0]
    assert len(collision.entity_ids) == 2
    assert len(result.snapshot.entities) == len(bundle.entities)
    pool = next(pool for pool in result.snapshot.pools if pool.entity_type == "person")
    assert set(collision.entity_ids) <= set(pool.entity_ids)
    assert pool.potential_distinct_count == 3
    assert pool.ambiguous_entity_ids == collision.entity_ids


def test_unknown_property_is_not_matched_by_suffix(biography: MaterialsBundle) -> None:
    fact = pick(biography, "birth")
    property_id = "synthetic:biography/property/unknown/birth"
    raw = next(p for p in biography.properties if p.property_id == fact.property_id)
    bundle = change_fact(biography, replace(fact, property_id=property_id))
    bundle = replace(
        bundle, properties=(*bundle.properties, replace(raw, property_id=property_id))
    )
    result = normalize_materials(bundle)
    assert "unknown_property" in codes(result)
    assert fact.id not in usable_ids(result)


def test_property_semantics_depend_on_subject_and_source_context(
    biography: MaterialsBundle,
) -> None:
    result = normalize_materials(biography)
    assert {
        fact.property_id
        for fact in result.snapshot.facts
        if "synthetic:biography/property/location" in fact.source_property_ids
    } == {"storage_location", "location"}
    assert {
        fact.property_id
        for fact in result.snapshot.facts
        if "synthetic:biography/property/material" in fact.source_property_ids
    } == {"body_material", "base_material", "tube_material"}
    material = pick(biography, "material")
    contexts = tuple(
        replace(p, property_label="arbitrary meaning")
        if (p.subject_id, p.property_id) == (material.subject_id, material.property_id)
        else p
        for p in biography.properties
    )
    result = normalize_materials(replace(biography, properties=contexts))
    assert "property_semantics_mismatch" in codes(result)
    assert material.id not in usable_ids(result)


def test_incomplete_and_missing_context(biography: MaterialsBundle) -> None:
    fact = pick(biography, "profession")
    contexts = tuple(
        replace(p, complete=False) if p.property_id == fact.property_id else p
        for p in biography.properties
    )
    result = normalize_materials(replace(biography, properties=contexts))
    assert "incomplete_property" in codes(result)
    assert fact.id not in usable_ids(result)
    assert any(
        g.property_id == "occupation" and not g.complete and g.status == "incomplete"
        for g in result.snapshot.groups
    )
    result = normalize_materials(
        replace(
            biography,
            properties=tuple(p for p in contexts if p.property_id != fact.property_id),
        )
    )
    assert "missing_property_context" in codes(result)


def test_duplicate_and_conflicting_qualifiers(biography: MaterialsBundle) -> None:
    fact = pick(biography, "membership")
    original = fact.qualifiers[0]
    result = normalize_materials(
        change_fact(biography, replace(fact, qualifiers=(original, original)))
    )
    assert "duplicate_qualifier" in codes(result)
    normalized = next(
        item for item in result.snapshot.facts if fact.id in item.source_fact_ids
    )
    assert len(normalized.qualifiers) == 1
    assert normalized.qualifiers[0].property_id == "start_date"
    assert len(normalized.sources[0].qualifiers) == 2
    result = normalize_materials(
        change_fact(
            biography,
            replace(
                fact,
                qualifiers=(
                    original,
                    replace(original, value=DateValue("date", "1880", "year")),
                ),
            ),
        )
    )
    assert "conflicting_qualifier" in codes(result)
    assert fact.id not in usable_ids(result)


def test_distinct_qualifier_contexts_do_not_merge(biography: MaterialsBundle) -> None:
    fact = pick(biography, "membership")
    extra = replace(
        fact,
        id=fact.id + "-later",
        qualifiers=(
            replace(fact.qualifiers[0], value=DateValue("date", "1900", "year")),
        ),
    )
    result = normalize_materials(append_fact(biography, extra))
    assert result.report.merged_duplicates == 0
    assert {fact.id, extra.id} <= usable_ids(result)
    assert (
        len([g for g in result.snapshot.groups if g.property_id == "membership"]) == 3
    )


def test_deprecated_and_preferred_ranks(biography: MaterialsBundle) -> None:
    fact = pick(biography, "birth")
    older = replace(
        fact,
        id=fact.id + "-old",
        rank="deprecated",
        value=DateValue("date", "1840", "year"),
    )
    preferred = replace(fact, id=fact.id + "-preferred", rank="preferred")
    result = normalize_materials(append_fact(append_fact(biography, older), preferred))
    assert {"deprecated_fact", "superseded_rank"} <= codes(result)
    assert preferred.id in usable_ids(result)
    assert {fact.id, older.id}.isdisjoint(usable_ids(result))
    result = normalize_materials(
        append_fact(biography, replace(preferred, evidence_ids=()))
    )
    assert fact.id not in usable_ids(result)
    assert "missing_evidence" in codes(result)


def test_unicode_and_case_sensitive_text(biography: MaterialsBundle) -> None:
    fact = pick(biography, "profession")
    first = replace(fact, value=TextValue("text", " Cafe\u0301  "))
    second = replace(first, id=fact.id + "-alias", value=TextValue("text", "CAFÉ"))
    result = normalize_materials(append_fact(change_fact(biography, first), second))
    item = next(
        item for item in result.snapshot.facts if fact.id in item.source_fact_ids
    )
    assert item.value == TextValue("text", "Café")
    assert item.comparison_key == ("text", "café")
    assert set(item.source_fact_ids) == {fact.id, second.id}
    assert {source.value for source in item.sources} == {first.value, second.value}
    title = pick(biography, "journal")
    result = normalize_materials(
        append_fact(
            change_fact(biography, replace(title, value=TextValue("text", "Alpha"))),
            replace(
                title, id=title.id + "-different-case", value=TextValue("text", "alpha")
            ),
        )
    )
    assert "single_value_conflict" in codes(result)


def test_date_precision_overlap_and_disjoint_values(biography: MaterialsBundle) -> None:
    fact = pick(biography, "birth")
    year = DateValue("date", "1842", "year")
    month = DateValue("date", "1842-03", "month")
    assert dates_overlap(year, month)
    assert dates_overlap(month, DateValue("date", "1842-03-08", "day"))
    assert not dates_overlap(month, DateValue("date", "1842-04", "month"))
    result = normalize_materials(
        append_fact(biography, replace(fact, id=fact.id + "-year", value=year))
    )
    group = next(g for g in result.snapshot.groups if g.property_id == "birth_date")
    assert group.status == "ambiguous"
    assert year in {item.value for item in group.facts}
    assert "date_precision_overlap" in codes(result)
    assert fact.id not in usable_ids(result)
    result = normalize_materials(
        append_fact(
            biography,
            replace(
                fact, id=fact.id + "-other", value=DateValue("date", "1843", "year")
            ),
        )
    )
    assert "single_value_conflict" in codes(result)


def test_decimal_equivalence_and_incompatible_units(biography: MaterialsBundle) -> None:
    fact = pick(biography, "diameter")
    assert isinstance(fact.value, QuantityValue)
    duplicate = replace(
        fact,
        id=fact.id + "-decimal",
        value=QuantityValue("quantity", Decimal("12.000"), fact.value.unit),
    )
    result = normalize_materials(append_fact(biography, duplicate))
    assert result.report.merged_duplicates == 1
    assert next(
        f.value for f in result.snapshot.facts if fact.id in f.source_fact_ids
    ) == (QuantityValue("quantity", Decimal("12"), "cm"))
    with localcontext() as context:
        context.prec = 3
        assert canonical_amount(Decimal("123456789.10000")) == Decimal("123456789.1")
    result = normalize_materials(
        append_fact(
            biography,
            replace(duplicate, value=QuantityValue("quantity", Decimal(".12"), "m")),
        )
    )
    assert "incompatible_units" in codes(result)
    assert fact.id not in usable_ids(result)


def test_unreachable_entities_excluded_from_facts_and_images(
    biography: MaterialsBundle,
) -> None:
    fact = pick(biography, "created-instrument")
    assert isinstance(fact.value, EntityValue)
    compass = fact.value.entity_id
    result = normalize_materials(change_fact(biography, replace(fact, evidence_ids=())))
    assert compass not in result.snapshot.reachable_entity_ids
    assert not any(item.subject_id == compass for item in result.snapshot.facts)
    assert not any(item.source.entity_id == compass for item in result.snapshot.images)
    assert {"unreachable_subject", "unreachable_image"} <= codes(result)
    assert compass in {key for pool in result.snapshot.pools for key in pool.entity_ids}


async def test_directed_graph_handles_cycles() -> None:
    bundle = await FixtureProvider().load("synthetic:culture")
    link = pick(bundle, "companion")
    assert isinstance(link.value, EntityValue)
    target = link.value.entity_id
    evidence = next(
        e
        for e in bundle.evidence
        if e.subject_id == target and e.source_type == SourceType.FACT
    )
    reverse = replace(
        link,
        id=link.id + "-return",
        subject_id=target,
        value=EntityValue("entity", link.subject_id),
        evidence_ids=(evidence.id,),
    )
    context = next(p for p in bundle.properties if p.property_id == link.property_id)
    bundle = append_fact(
        replace(
            bundle, properties=(*bundle.properties, replace(context, subject_id=target))
        ),
        reverse,
    )
    result = normalize_materials(bundle)
    edges = {(edge.subject_id, edge.target_id) for edge in result.snapshot.relations}
    assert (target, link.subject_id) in edges
    assert (link.subject_id, target) in edges
    assert len(set(result.snapshot.reachable_entity_ids)) == len(
        result.snapshot.reachable_entity_ids
    )
    assert all(edge.fact.evidence_ids for edge in result.snapshot.relations)


def test_reject_cross_snapshot_evidence_and_bad_types(
    biography: MaterialsBundle,
) -> None:
    fact = pick(biography, "birth")
    result = normalize_materials(
        change_fact(
            biography,
            replace(fact, evidence_ids=("synthetic:cinema/evidence/fact/example",)),
        )
    )
    assert "origin_mismatch" in codes(result)
    assert fact.id not in usable_ids(result)
    result = normalize_materials(
        change_fact(biography, replace(fact, value=TextValue("text", "1842")))
    )
    assert "value_type_mismatch" in codes(result)
    image = biography.images[0]
    result = normalize_materials(
        replace(
            biography,
            images=(
                replace(
                    image,
                    evidence_ids=(
                        next(
                            e.id
                            for e in biography.evidence
                            if e.subject_id == image.entity_id
                            and e.source_type == SourceType.ARTICLE
                        ),
                    ),
                ),
                *biography.images[1:],
            ),
        )
    )
    assert "evidence_type_mismatch" in codes(result)
    assert result.report.rejected_images == 1


def test_pool_rejects_wrong_and_missing_members(biography: MaterialsBundle) -> None:
    pool = biography.pools[0]
    wrong = next(e.id for e in biography.entities if e.entity_type != pool.entity_type)
    extra = EntityPool(
        pool.id,
        pool.entity_type,
        (*pool.entity_ids, pool.entity_ids[0], wrong, "unknown"),
    )
    result = normalize_materials(
        replace(biography, pools=(extra, *biography.pools[1:]))
    )
    assert {
        "duplicate_pool_member",
        "pool_type_mismatch",
        "unknown_pool_entity",
    } <= codes(result)
    normalized = next(p for p in result.snapshot.pools if p.id == pool.id)
    assert set(normalized.entity_ids) == set(pool.entity_ids)


def test_snapshot_is_immutable_including_references() -> None:
    # In-memory neutral-provider input exercises nested reference freezing;
    # no real provider or external request is involved.
    refs = {"details": {"pages": [1, 2]}}
    entity = MaterialEntity("person-1", "Example", "person", (), "r1", ("ev1",))
    proof = MaterialEvidence(
        "ev1",
        SourceType.ARTICLE,
        "local:record",
        entity.id,
        "r1",
        "Identity",
        references=(refs,),
    )
    fact = MaterialFact(
        "fact1",
        entity.id,
        "provider:birth",
        DateValue("date", "1900", "year"),
        "r1",
        ("ev2",),
    )
    evidence = MaterialEvidence(
        "ev2", SourceType.FACT, "local:fact", entity.id, "r1", "Birth 1900"
    )
    bundle = MaterialsBundle(
        1,
        MaterialTopic("topic1", entity.id, "Example", "", "person"),
        MaterialOrigin("real", "test", "dataset1", "v1"),
        (entity,),
        (fact,),
        (PropertyContext(entity.id, fact.property_id, "Birth", "single", True, "r1"),),
        (),
        (),
        (proof, evidence),
    )
    mapping = PropertyMapping(
        {fact.property_id: PropertyRule("birth_date", ("person",), "date")}, {}
    )
    snapshot = normalize_materials(bundle, mapping).snapshot
    assert len(snapshot.facts) == 1
    frozen = snapshot.evidence[0].references[0]
    with pytest.raises(TypeError):
        frozen["details"] = {}
    with pytest.raises(TypeError):
        frozen["details"]["pages"][0] = 7
    refs["details"]["pages"].append(3)
    assert frozen["details"]["pages"] == (1, 2)
    with pytest.raises(FrozenInstanceError):
        snapshot.origin = bundle.origin


def test_order_independence_and_original_bundle(biography: MaterialsBundle) -> None:
    original = deepcopy(biography)
    result = normalize_materials(biography)
    reordered = replace(
        biography,
        facts=tuple(reversed(biography.facts)),
        properties=tuple(reversed(biography.properties)),
        entities=tuple(reversed(biography.entities)),
        evidence=tuple(reversed(biography.evidence)),
        images=tuple(reversed(biography.images)),
        pools=tuple(reversed(biography.pools)),
    )
    assert result == normalize_materials(reordered)
    assert biography == original


def test_same_entity_id_merges_only_compatible_identity(
    biography: MaterialsBundle,
) -> None:
    entity = biography.entities[0]
    duplicate = replace(entity, aliases=(*entity.aliases, "Additional alias"))
    result = normalize_materials(
        replace(biography, entities=(*biography.entities, duplicate))
    )
    assert "duplicate_entity" in codes(result)
    assert len(result.snapshot.entities) == len(biography.entities)
    assert "Additional alias" in next(
        e.aliases for e in result.snapshot.entities if e.id == entity.id
    )
    result = normalize_materials(
        replace(
            biography, entities=(*biography.entities, replace(duplicate, revision="r0"))
        )
    )
    assert "conflicting_entity" in codes(result)
    assert entity.id not in {e.id for e in result.snapshot.entities}


def test_different_precision_qualifiers_overlap_in_single_group(
    biography: MaterialsBundle,
) -> None:
    fact = pick(biography, "birth")
    raw_property = biography.origin.dataset_id + "/property/from"
    year = Qualifier(raw_property, DateValue("date", "1870", "year"))
    month = Qualifier(raw_property, DateValue("date", "1870-05", "month"))
    mapping = fixture_property_mapping(biography.origin.dataset_id)
    mapping = replace(
        mapping,
        qualifiers={
            **mapping.qualifiers,
            raw_property: QualifierRule(
                "start_date", ("birth_date", "membership"), "date"
            ),
        },
    )
    first = replace(fact, qualifiers=(year,))
    second = replace(
        fact,
        id=fact.id + "-conflict",
        qualifiers=(month,),
        value=DateValue("date", "1843", "year"),
    )
    result = normalize_materials(
        append_fact(change_fact(biography, first), second), mapping
    )
    assert "overlapping_qualifier_context" in codes(result)
    assert {first.id, second.id}.isdisjoint(usable_ids(result))
    distinct = replace(
        second, qualifiers=(replace(month, value=DateValue("date", "1880", "year")),)
    )
    result = normalize_materials(
        append_fact(change_fact(biography, first), distinct), mapping
    )
    assert {first.id, distinct.id} <= usable_ids(result)


@pytest.mark.parametrize(
    ("defect", "reason"),
    [
        ("subject", "evidence_subject_mismatch"),
        ("revision", "evidence_revision_mismatch"),
        ("quote", "empty_evidence"),
        ("type", "evidence_type_mismatch"),
    ],
)
def test_evidence_must_match_subject_revision_and_type(
    biography: MaterialsBundle,
    defect: str,
    reason: str,
) -> None:
    fact = pick(biography, "birth")
    proof = next(e for e in biography.evidence if e.id == fact.evidence_ids[0])
    if defect == "subject":
        other = next(e for e in biography.entities if e.id != fact.subject_id)
        modified = replace(proof, subject_id=other.id)
    elif defect == "revision":
        modified = replace(proof, revision="r0")
    elif defect == "quote":
        modified = replace(proof, excerpt="  ...  ")
    else:
        modified = replace(proof, source_type=SourceType.IMAGE)
    bundle = replace(
        biography,
        evidence=tuple(modified if e.id == proof.id else e for e in biography.evidence),
    )
    result = normalize_materials(bundle)
    assert reason in codes(result)
    assert fact.id not in usable_ids(result)


def test_missing_subject_and_related_entity(biography: MaterialsBundle) -> None:
    fact = pick(biography, "birthplace")
    missing = biography.origin.dataset_id + "/entity/absent"
    result = normalize_materials(
        change_fact(biography, replace(fact, subject_id=missing))
    )
    assert "unknown_subject" in codes(result)
    assert fact.id not in usable_ids(result)
    result = normalize_materials(
        change_fact(biography, replace(fact, value=EntityValue("entity", missing)))
    )
    assert "unknown_related_entity" in codes(result)
    assert fact.id not in usable_ids(result)


def test_invalid_snapshot_origin_excludes_materials(biography: MaterialsBundle) -> None:
    bundle = replace(
        biography, origin=replace(biography.origin, dataset_id="synthetic:cinema")
    )
    result = normalize_materials(bundle)
    assert "origin_mismatch" in codes(result)
    assert not result.snapshot.facts
    assert not result.snapshot.images
    assert result.report.rejected_facts == len(bundle.facts)
