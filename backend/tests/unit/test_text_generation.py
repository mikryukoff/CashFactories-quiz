import random
import socket
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal
from pathlib import Path

import pytest

from backend.app.domain.enums import Difficulty, QuestionType, SourceType
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import (
    DateValue,
    EntityValue,
    MaterialEntity,
    MaterialEvidence,
    MaterialFact,
    MaterialOrigin,
    MaterialsBundle,
    MaterialTopic,
    PropertyContext,
    QuantityValue,
    TextValue,
)
from backend.app.domain.models.material_properties import PropertyMapping, PropertyRule
from backend.app.domain.models.material_values import dates_overlap, name_key, value_key
from backend.app.domain.models.normalized_materials import (
    NormalizedFact,
    NormalizedSnapshot,
)
from backend.app.domain.models.question_candidate import (
    QuestionCandidate,
    TextGenerationResult,
)
from backend.app.domain.question_distractors import DistractorGenerator
from backend.app.domain.text_generation import generate_text_candidates
from backend.app.domain.text_templates import TEXT_TEMPLATES
from backend.app.infrastructure.files.fixture_provider import FixtureProvider


async def load_snapshot(slug: str, *, negative: bool = False) -> NormalizedSnapshot:
    provider = FixtureProvider(collection="negative" if negative else "topics")
    return normalize_materials(await provider.load(f"synthetic:{slug}")).snapshot


@pytest.fixture
async def biography() -> NormalizedSnapshot:
    return await load_snapshot("biography")


@pytest.fixture
async def cinema() -> NormalizedSnapshot:
    return await load_snapshot("cinema")


def reasons(result: TextGenerationResult) -> set[str]:
    return {issue.code for issue in result.report.issues}


def selected(candidate: QuestionCandidate) -> str:
    return next(
        o.text for o in candidate.options if o.id == candidate.correct_option_id
    )


def pick_fact(snapshot: NormalizedSnapshot, property_id: str) -> NormalizedFact:
    return next(fact for fact in snapshot.facts if fact.property_id == property_id)


def replace_fact(
    snapshot: NormalizedSnapshot, before: NormalizedFact, after: NormalizedFact
) -> NormalizedSnapshot:
    return replace(
        snapshot,
        groups=tuple(
            replace(
                group, facts=tuple(after if f == before else f for f in group.facts)
            )
            if before in group.facts
            else group
            for group in snapshot.groups
        ),
    )


@pytest.mark.parametrize(
    ("slug", "count"),
    [
        ("biography", 28),
        ("culture", 27),
        ("cinema", 31),
    ],
)
async def test_main_topics_generate_valid_candidates(slug: str, count: int) -> None:
    snapshot = await load_snapshot(slug)
    result = generate_text_candidates(snapshot)
    assert len(result.candidates) == count
    assert result.report.considered_facts == len(snapshot.facts)
    assert (
        result.report.generated_candidates + result.report.rejected_candidates
        == len(snapshot.facts)
    )
    assert sum(n for _, n in result.report.by_property) == count
    assert sum(n for _, n in result.report.by_value_kind) == count
    assert sum(n for _, n in result.report.by_difficulty) == count
    assert result.report.root_questions + result.report.related_questions == count
    assert set(dict(result.report.by_difficulty)) == {1, 2, 3}
    assert len({c.id for c in result.candidates}) == count
    assert {"insufficient_distractors"} <= reasons(result)
    evidence = {item.id for item in snapshot.evidence}
    for candidate in result.candidates:
        assert candidate.type == QuestionType.MULTIPLE_CHOICE
        assert candidate.origin == snapshot.origin
        assert candidate.topic_id == snapshot.topic.id
        assert candidate.fact in snapshot.facts
        assert candidate.text.endswith("?") and "{" not in candidate.text
        assert "synthetic:" not in candidate.text
        assert candidate.explanation
        assert len(candidate.options) == 4
        assert len({name_key(o.text) for o in candidate.options}) == 4
        assert len({o.comparison_key for o in candidate.options}) == 4
        assert len({o.id for o in candidate.options}) == 4
        correct = [o for o in candidate.options if o.id == candidate.correct_option_id]
        assert len(correct) == 1 and correct[0].value == candidate.correct_value
        assert correct[0].comparison_key == candidate.fact.comparison_key
        assert all(
            o.value.kind == candidate.correct_value.kind for o in candidate.options
        )
        assert candidate.source_fact_ids == candidate.fact.source_fact_ids
        assert candidate.fact.evidence_ids
        assert set(candidate.evidence_ids) <= evidence
        assert candidate.semantic_goal.answer_key == candidate.fact.comparison_key
        assert candidate.semantic_goal.source_fact_ids == candidate.source_fact_ids
        assert candidate.semantic_goal.qualifier_key == candidate.fact.qualifier_key
        assert candidate.image_source_id is None
        current = snapshot.topic.root_entity_id
        for edge in candidate.relation_path:
            assert edge.subject_id == current
            assert edge in snapshot.relations
            assert set(edge.fact.evidence_ids) <= set(candidate.evidence_ids)
            current = edge.target_id
        assert current == candidate.subject_id


async def test_registry_covers_canonical_properties() -> None:
    assert (
        len({template.id for template in TEXT_TEMPLATES}) == len(TEXT_TEMPLATES) == 59
    )
    facts = []
    for slug in ("biography", "culture", "cinema"):
        snapshot = await load_snapshot(slug)
        entities = {e.id: e for e in snapshot.entities}
        for fact in snapshot.facts:
            facts.append(fact.property_id)
            matching = [
                t
                for t in TEXT_TEMPLATES
                if t.property_id == fact.property_id
                and entities[fact.subject_id].entity_type in t.subject_types
                and fact.value.kind == t.value_kind
            ]
            assert len(matching) == 1
    assert set(facts) == {template.property_id for template in TEXT_TEMPLATES}


def test_russian_biography_questions_and_answer_leakage(
    biography: NormalizedSnapshot,
) -> None:
    result = generate_text_candidates(biography)
    root = [
        c for c in result.candidates if c.subject_id == biography.topic.root_entity_id
    ]
    assert any(c.text == "Когда родился человек по имени «Арель Венн»?" for c in root)
    assert any(
        c.text.startswith("В каком месяце и году началась первая экспедиция")
        for c in root
    )
    assert "answer_in_prompt" in reasons(result)
    assert not any(c.fact.property_id == "marker_count" for c in result.candidates)
    membership = [c for c in root if c.fact.property_id == "membership"]
    assert len(membership) == 2
    assert all(c.difficulty == Difficulty.HARD for c in membership)
    assert any("в 1870 году?" in c.text for c in membership)
    assert any("в 1882 году?" in c.text for c in membership)
    # Other memberships in explicitly disjoint, complete start-date contexts
    # are false answers to this particular date-qualified question.
    for candidate in membership:
        other = next(c for c in membership if c.id != candidate.id)
        assert other.correct_value in {
            o.value for o in candidate.options if o.id != candidate.correct_option_id
        }


def test_roles_and_prop_context(cinema: NormalizedSnapshot) -> None:
    result = generate_text_candidates(cinema)
    roles = [c for c in result.candidates if c.fact.property_id == "cast"]
    assert len(roles) == 2
    assert all(c.difficulty == Difficulty.HARD for c in roles)
    assert {selected(c) for c in roles} == {"Рима Дель", "Тесс Альмор"}
    assert any("роль «Ночная смотрительница»" in c.text for c in roles)
    # The film title and museum name already contain inflected city names.
    assert not any(c.fact.property_id == "filming_city" for c in result.candidates)
    assert sum(i.code == "answer_in_prompt" for i in result.report.issues) == 2
    scenes = [c for c in result.candidates if c.fact.property_id == "first_scene"]
    assert len(scenes) == 3
    for candidate in scenes:
        assert "фильма «Огни над Орвелем»" in candidate.text
        assert candidate.semantic_goal.context_entity_ids == (
            cinema.topic.root_entity_id,
        )
        assert candidate.relation_path[-1].fact.property_id == "film_prop"
        assert all(
            isinstance(o.value, QuantityValue)
            and Decimal(1) <= o.value.amount <= Decimal(46)
            for o in candidate.options
        )


def test_ambiguous_role_rejected(cinema: NormalizedSnapshot) -> None:
    groups = [g for g in cinema.groups if g.property_id == "cast"]
    first, second = groups
    altered = replace(
        second,
        qualifiers=first.qualifiers,
        qualifier_key=first.qualifier_key,
        facts=tuple(
            replace(f, qualifiers=first.qualifiers, qualifier_key=first.qualifier_key)
            for f in second.facts
        ),
    )
    snapshot = replace(
        cinema, groups=tuple(altered if g == second else g for g in cinema.groups)
    )
    result = generate_text_candidates(snapshot)
    assert not any(c.fact.property_id == "cast" for c in result.candidates)
    assert any(
        issue.code == "ambiguous_context" and issue.property_id == "cast"
        for issue in result.report.issues
    )


def test_entity_options_use_proven_comparable_pools(
    biography: NormalizedSnapshot,
) -> None:
    result = generate_text_candidates(biography)
    entities = {e.id: e for e in biography.entities}
    pools = {p.id: p for p in biography.pools}
    for candidate in result.candidates:
        correct = candidate.correct_value
        if not isinstance(correct, EntityValue):
            continue
        ids = set()
        for option in candidate.options:
            assert isinstance(option.value, EntityValue)
            assert (
                entities[option.value.entity_id].entity_type
                == entities[correct.entity_id].entity_type
            )
            assert option.value.entity_id not in ids
            ids.add(option.value.entity_id)
            if option.id != candidate.correct_option_id:
                assert option.provenance.method == "entity_pool"
                assert option.provenance.evidence_ids
                assert option.provenance.pool_ids
                assert any(
                    {option.value.entity_id, correct.entity_id}
                    <= set(pools[key].entity_ids)
                    for key in option.provenance.pool_ids
                )
                assert option.value.entity_id != candidate.subject_id


@pytest.mark.parametrize(
    ("value", "precision"),
    [
        ("0001", "year"),
        ("9999", "year"),
        ("0001-01", "month"),
        ("9999-12", "month"),
        ("0001-01-01", "day"),
        ("9999-12-31", "day"),
        ("2000-02-29", "day"),
    ],
)
def test_calendar_alternatives_keep_precision_and_bounds(
    biography: NormalizedSnapshot,
    value: str,
    precision: str,
) -> None:
    correct = DateValue("date", value, precision)
    result = DistractorGenerator(biography).date_options("candidate", correct, ())
    assert result.reason is None and len(result.options) >= 3
    assert len({option.comparison_key for option in result.options}) == len(
        result.options
    )
    for option in result.options:
        assert isinstance(option.value, DateValue)
        assert option.value.precision == correct.precision
        assert not dates_overlap(correct, option.value)
        assert option.provenance.method == "date_offset"
        assert (
            not option.provenance.evidence_ids and not option.provenance.source_fact_ids
        )


def test_date_alternatives_exclude_overlapping_true_dates(
    biography: NormalizedSnapshot,
) -> None:
    correct = DateValue("date", "2000-01-01", "day")
    year = DateValue("date", "2000", "year")
    truth = replace(pick_fact(biography, "birth_date"), value=year)
    result = DistractorGenerator(biography).date_options("candidate", correct, (truth,))
    assert result.reason is None
    assert all(
        isinstance(o.value, DateValue) and not dates_overlap(o.value, year)
        for o in result.options
    )


def test_decimal_alternatives_same_unit_and_display_precision(
    biography: NormalizedSnapshot,
) -> None:
    fact = pick_fact(biography, "diameter")
    value = QuantityValue("quantity", Decimal("12.40"), "cm")
    fact = replace(fact, value=value, comparison_key=value_key(value))
    template = next(t for t in TEXT_TEMPLATES if t.property_id == "diameter")
    result = DistractorGenerator(biography).quantity_options(
        "candidate", template, fact, (fact,)
    )
    assert len(result.options) >= 3
    for option in result.options:
        assert isinstance(option.value, QuantityValue)
        assert isinstance(option.value.amount, Decimal)
        assert option.value.unit == "cm"
        assert option.value.amount != value.amount
        assert option.text.split()[0].split(",")[1].isdigit()
        assert len(option.text.split()[0].split(",")[1]) == 1
        assert (
            not option.provenance.evidence_ids and not option.provenance.source_fact_ids
        )
        assert option.provenance.method == "quantity_offset"


@pytest.mark.parametrize(
    ("property_id", "amount", "unit"),
    [
        ("expedition_count", "2.5", "1"),
        ("expedition_count", "-1", "1"),
        ("diameter", "-3", "cm"),
        ("diameter", "12", "unknown"),
        ("diameter", "10000000000000", "cm"),
        ("duration", "0", "min"),
    ],
)
def test_quantity_range_rejects_invalid_inputs(
    biography: NormalizedSnapshot,
    cinema: NormalizedSnapshot,
    property_id: str,
    amount: str,
    unit: str,
) -> None:
    snapshot = cinema if property_id == "duration" else biography
    value = QuantityValue("quantity", Decimal(amount), unit)
    fact = replace(
        pick_fact(snapshot, property_id), value=value, comparison_key=value_key(value)
    )
    template = next(t for t in TEXT_TEMPLATES if t.property_id == property_id)
    result = DistractorGenerator(snapshot).quantity_options(
        "candidate", template, fact, (fact,)
    )
    assert result.reason == "invalid_quantity_range" and not result.options


def test_count_alternatives_are_integral_and_nonnegative(
    biography: NormalizedSnapshot,
) -> None:
    result = generate_text_candidates(biography)
    candidate = next(
        c for c in result.candidates if c.fact.property_id == "expedition_count"
    )
    assert all(
        isinstance(o.value, QuantityValue)
        and o.value.unit == "1"
        and o.value.amount == o.value.amount.to_integral_value()
        and o.value.amount >= 0
        for o in candidate.options
    )


def _text_snapshot() -> NormalizedSnapshot:
    # An isolated, in-memory provider contract with arbitrary source IDs.
    # It exercises text alternatives without modifying any shipped fixtures.
    entities = []
    evidence = []
    facts = []
    contexts = []
    for index in range(6):
        key = f"synthetic:unit/person/{index}"
        proof = f"synthetic:unit/identity/{index}"
        entities.append(
            MaterialEntity(key, f"Персона {index}", "person", (), "v1", (proof,))
        )
        evidence.append(
            MaterialEvidence(
                proof,
                SourceType.ARTICLE,
                f"synthetic:unit.json#{proof}",
                key,
                "v1",
                f"Персона {index}",
            )
        )
    root = entities[0].id
    occupation = "synthetic:unit/property/not-wikidata"
    mentor = "synthetic:unit/property/links"
    other = "synthetic:unit/property/other-value"

    def add(subject: str, prop: str, value: TextValue | EntityValue) -> None:
        identifier = f"synthetic:unit/fact/{len(facts)}"
        proof = f"{identifier}/evidence"
        facts.append(MaterialFact(identifier, subject, prop, value, "v1", (proof,)))
        evidence.append(
            MaterialEvidence(
                proof,
                SourceType.FACT,
                f"synthetic:unit.json#{proof}",
                subject,
                "v1",
                f"Локальное утверждение {value}",
            )
        )

    for text in ("картограф", "исследователь"):
        add(root, occupation, TextValue("text", text))
    contexts.append(
        PropertyContext(root, occupation, "Деятельность", "multiple", True, "v1")
    )
    for entity, text in zip(
        entities[1:],
        ("архитектор", "музыкант", "художник", "КАРТОГРАФ", "исследователь"),
        strict=True,
    ):
        add(root, mentor, EntityValue("entity", entity.id))
        add(entity.id, occupation, TextValue("text", text))
        contexts.append(
            PropertyContext(entity.id, occupation, "Деятельность", "single", True, "v1")
        )
    contexts.append(
        PropertyContext(root, mentor, "Связанные лица", "multiple", True, "v1")
    )
    add(entities[1].id, other, TextValue("text", "Случайное название"))
    contexts.append(
        PropertyContext(entities[1].id, other, "Дневник", "single", True, "v1")
    )
    bundle = MaterialsBundle(
        1,
        MaterialTopic("synthetic:unit", root, "Учебная тема", "", "person"),
        MaterialOrigin("synthetic", "unit-test", "synthetic:unit", "v1"),
        tuple(entities),
        tuple(facts),
        tuple(contexts),
        (),
        (),
        tuple(evidence),
    )
    mapping = PropertyMapping(
        {
            occupation: PropertyRule(
                "occupation", ("person",), "text", case_insensitive_text=True
            ),
            mentor: PropertyRule("mentor", ("person",), "entity", ("person",)),
            other: PropertyRule("journal_title", ("person",), "text"),
        },
        {},
    )
    return normalize_materials(bundle, mapping).snapshot


def test_text_candidates_exclude_all_true_values_and_other_properties() -> None:
    snapshot = _text_snapshot()
    result = generate_text_candidates(snapshot)
    root = [
        c for c in result.candidates if c.subject_id == snapshot.topic.root_entity_id
    ]
    assert len(root) == 2
    assert {selected(c) for c in root} == {"картограф", "исследователь"}
    for candidate in root:
        assert candidate.template_id == "occupation.one_of"
        assert candidate.origin.provider == "unit-test"
        assert "Какой из перечисленных" in candidate.text
        wrong = [o for o in candidate.options if o.id != candidate.correct_option_id]
        assert {o.text for o in wrong} == {"архитектор", "музыкант", "художник"}
        assert all(
            o.provenance.method == "text_fact"
            and o.provenance.source_fact_ids
            and o.provenance.evidence_ids
            for o in wrong
        )
        assert "not-wikidata" not in candidate.text
    assert any(
        i.property_id == "journal_title" and i.code == "insufficient_distractors"
        for i in result.report.issues
    )


@pytest.mark.parametrize(
    ("slug", "count"),
    [
        ("insufficient-facts", 2),
        ("no-images", 2),
        ("insufficient-alternatives", 1),
        ("duplicate-claims", 2),
        ("multiple-values", 2),
        ("conflicting-values", 1),
        ("missing-evidence", 0),
        ("revision-mismatch", 1),
        ("ambiguous-aliases", 2),
        ("image-entity-mismatch", 2),
    ],
)
async def test_negative_sets_generate_only_eligible_questions(
    slug: str, count: int
) -> None:
    snapshot = await load_snapshot(slug, negative=True)
    result = generate_text_candidates(snapshot)
    assert len(result.candidates) == count
    assert all(candidate.fact in snapshot.facts for candidate in result.candidates)
    if slug == "duplicate-claims":
        birth = [c for c in result.candidates if c.fact.property_id == "birth_date"]
        assert len(birth) == 1 and len(birth[0].source_fact_ids) == 2
    if slug in ("conflicting-values", "missing-evidence", "revision-mismatch"):
        assert not any(c.fact.property_id == "birth_date" for c in result.candidates)
    if slug == "insufficient-alternatives":
        assert "insufficient_distractors" in reasons(result)
        assert all(isinstance(c.correct_value, DateValue) for c in result.candidates)
    if slug == "ambiguous-aliases":
        assert "conflicting_option_names" in reasons(result)
    if slug in ("no-images", "image-entity-mismatch"):
        assert result.candidates


def test_incomplete_context_and_missing_evidence(biography: NormalizedSnapshot) -> None:
    fact = pick_fact(biography, "birth_date")
    incomplete = replace(
        biography,
        groups=tuple(
            replace(g, complete=False) if fact in g.facts else g
            for g in biography.groups
        ),
    )
    result = generate_text_candidates(incomplete)
    assert "incomplete_answer_set" in reasons(result)
    assert not any(c.fact == fact for c in result.candidates)
    evidence_missing = replace(
        biography,
        evidence=tuple(e for e in biography.evidence if e.id not in fact.evidence_ids),
    )
    result = generate_text_candidates(evidence_missing)
    assert "missing_evidence" in reasons(result)
    assert not any(c.fact == fact for c in result.candidates)


def test_missing_path_never_generates_related_questions(
    biography: NormalizedSnapshot,
) -> None:
    result = generate_text_candidates(replace(biography, relations=()))
    assert "missing_relation_path" in reasons(result)
    assert result.candidates and result.report.related_questions == 0
    assert all(
        c.subject_id == biography.topic.root_entity_id and not c.relation_path
        for c in result.candidates
    )


def test_unknown_property_and_mismatched_template(
    biography: NormalizedSnapshot,
) -> None:
    fact = pick_fact(biography, "birth_date")
    changed = replace(fact, property_id="unknown.birth_date")
    unsupported = generate_text_candidates(replace_fact(biography, fact, changed))
    assert "unsupported_property" in reasons(unsupported)
    wrong_value = TextValue("text", "дата")
    mismatched = generate_text_candidates(
        replace_fact(
            biography,
            fact,
            replace(fact, value=wrong_value, comparison_key=value_key(wrong_value)),
        )
    )
    assert "template_not_applicable" in reasons(mismatched)


def test_reproducible_seed_order_and_stable_ids(biography: NormalizedSnapshot) -> None:
    state = random.getstate()
    first = generate_text_candidates(biography, seed=42)
    assert first == generate_text_candidates(biography, seed=42)
    reordered = replace(
        biography,
        entities=tuple(reversed(biography.entities)),
        evidence=tuple(reversed(biography.evidence)),
        groups=tuple(
            replace(g, facts=tuple(reversed(g.facts)))
            for g in reversed(biography.groups)
        ),
        relations=tuple(reversed(biography.relations)),
        pools=tuple(reversed(biography.pools)),
        names=tuple(reversed(biography.names)),
    )
    assert first == generate_text_candidates(reordered, seed=42)
    second = generate_text_candidates(biography, seed=7)
    assert [
        (c.id, c.correct_option_id, c.correct_value, c.semantic_goal)
        for c in first.candidates
    ] == [
        (c.id, c.correct_option_id, c.correct_value, c.semantic_goal)
        for c in second.candidates
    ]
    assert any(
        a.options != b.options
        for a, b in zip(first.candidates, second.candidates, strict=True)
    )
    assert {
        next(i for i, o in enumerate(c.options) if o.id == c.correct_option_id)
        for c in first.candidates
    } == {0, 1, 2, 3}
    assert random.getstate() == state
    with pytest.raises(FrozenInstanceError):
        first.candidates[0].text = "modified"
    with pytest.raises(ValueError, match="supported fact"):
        replace(first.candidates[0], fact=None)


def test_generation_has_no_io_or_input_mutation(
    biography: NormalizedSnapshot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbid(*args: object, **kwargs: object) -> None:
        pytest.fail("Domain generation attempted I/O")

    expected = generate_text_candidates(biography)
    original = repr(biography)
    monkeypatch.setattr(socket.socket, "connect", forbid)
    monkeypatch.setattr(socket, "getaddrinfo", forbid)
    monkeypatch.setattr(Path, "open", forbid)
    monkeypatch.setattr("builtins.open", forbid)
    assert generate_text_candidates(biography) == expected
    assert repr(biography) == original
