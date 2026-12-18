"""Pure normalization of a single material snapshot."""

from collections import defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass, replace
from itertools import combinations
from types import MappingProxyType
from typing import Protocol

from backend.app.domain.enums import SourceType
from backend.app.domain.models.generation_materials import (
    DateValue,
    EntityValue,
    MaterialEntity,
    MaterialEvidence,
    MaterialFact,
    MaterialsBundle,
    MaterialValue,
    PropertyContext,
    Qualifier,
    QuantityValue,
    TextValue,
)
from backend.app.domain.models.material_properties import (
    PropertyMapping,
    PropertyRule,
    fixture_property_mapping,
)
from backend.app.domain.models.material_values import (
    QualifierKey,
    ValueKey,
    clean_text,
    dates_overlap,
    name_key,
    normalize_value,
    value_key,
)
from backend.app.domain.models.normalized_materials import (
    GroupStatus,
    NameEntry,
    NormalizationIssue,
    NormalizationReport,
    NormalizationResult,
    NormalizedFact,
    NormalizedGroup,
    NormalizedImage,
    NormalizedPool,
    NormalizedRelation,
    NormalizedSnapshot,
)

type BaseKey = tuple[str, str, str]


class _Identified(Protocol):
    @property
    def id(self) -> str: ...


@dataclass(frozen=True, slots=True)
class _PreparedFact:
    source: MaterialFact
    value: MaterialValue
    value_key: ValueKey
    qualifiers: tuple[Qualifier, ...]


def _freeze_json(value: object) -> object:
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("Reference keys must be strings")
        return MappingProxyType(
            {key: _freeze_json(item) for key, item in sorted(value.items())}
        )
    if isinstance(value, (tuple, list)):
        return tuple(_freeze_json(item) for item in value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ValueError("Reference is not JSON data")


def _freeze_reference(value: Mapping[str, object]) -> Mapping[str, object]:
    if not all(isinstance(key, str) for key in value):
        raise ValueError("Reference keys must be strings")
    return MappingProxyType(
        {key: _freeze_json(item) for key, item in sorted(value.items())}
    )


def _qualifier_sort_key(qualifier: Qualifier) -> tuple[str, ValueKey, str]:
    return qualifier.property_id, value_key(qualifier.value), repr(qualifier.value)


def _reachable(root: str, adjacency: Mapping[str, set[str]]) -> set[str]:
    visited = {root}
    pending = deque([root])
    while pending:
        for target in adjacency.get(pending.popleft(), set()) - visited:
            visited.add(target)
            pending.append(target)
    return visited


def _contexts_overlap(left: NormalizedGroup, right: NormalizedGroup) -> bool:
    left_keys, right_keys = dict(left.qualifier_key), dict(right.qualifier_key)
    left_values = {item.property_id: item.value for item in left.qualifiers}
    right_values = {item.property_id: item.value for item in right.qualifiers}
    # An unspecified qualifier cannot prove two contexts are disjoint.
    for key in left_keys.keys() & right_keys.keys():
        if left_keys[key] == right_keys[key]:
            continue
        first, second = left_values[key], right_values[key]
        if not (
            isinstance(first, DateValue)
            and isinstance(second, DateValue)
            and dates_overlap(first, second)
        ):
            return False
    return True


class _Normalizer:
    def __init__(self, bundle: MaterialsBundle, mapping: PropertyMapping) -> None:
        self.bundle = bundle
        self.mapping = mapping
        self.issues: list[NormalizationIssue] = []
        self.entities: dict[str, MaterialEntity] = {}
        self.evidence: dict[str, MaterialEvidence] = {}

    def issue(self, code: str, kind: str, *ids: str, detail: str = "") -> None:
        self.issues.append(
            NormalizationIssue(code, kind, tuple(sorted(set(ids))), detail)
        )

    def index[T: _Identified](self, records: tuple[T, ...], kind: str) -> dict[str, T]:
        grouped: dict[str, list[T]] = defaultdict(list)
        for record in records:
            grouped[record.id].append(record)
        result = {}
        for key, items in sorted(grouped.items()):
            if len(items) != 1:
                self.issue("duplicate_record_id", kind, key)
            elif not self.belongs(key):
                self.issue("origin_mismatch", kind, key)
            else:
                result[key] = items[0]
        return result

    def belongs(self, identifier: str) -> bool:
        origin = self.bundle.origin
        if origin.kind == "synthetic":
            prefix = origin.dataset_id + "/"
            return identifier.startswith(prefix) and identifier != prefix
        return bool(identifier.strip()) and not identifier.startswith("synthetic:")

    def valid_origin(self) -> bool:
        origin = self.bundle.origin
        valid = (
            self.bundle.schema_version == 1
            and origin.kind in ("synthetic", "real")
            and bool(self.bundle.topic.id.strip() and self.bundle.topic.title.strip())
            and bool(
                origin.provider.strip()
                and origin.dataset_id.strip()
                and origin.revision.strip()
            )
            and self.belongs(self.bundle.topic.root_entity_id)
        )
        if origin.kind == "synthetic":
            valid = (
                valid
                and origin.dataset_id.startswith("synthetic:")
                and origin.dataset_id == self.bundle.topic.id
            )
        else:
            valid = (
                valid
                and not origin.dataset_id.startswith("synthetic:")
                and not self.bundle.topic.id.startswith("synthetic:")
            )
        if not valid:
            self.issue("origin_mismatch", "snapshot", self.bundle.topic.id)
            self.issue(
                "invalid_snapshot_origin", "fact", *(f.id for f in self.bundle.facts)
            )
            self.issue(
                "invalid_snapshot_origin", "image", *(i.id for i in self.bundle.images)
            )
        return valid

    def load_evidence(self, entities: Mapping[str, MaterialEntity]) -> None:
        origin = self.bundle.origin
        for item in self.index(self.bundle.evidence, "evidence").values():
            entity = entities.get(item.subject_id)
            if entity is None:
                self.issue("evidence_unknown_subject", "evidence", item.id)
                continue
            if item.revision != entity.revision:
                self.issue("evidence_revision_mismatch", "evidence", item.id)
                continue
            if not any(char.isalnum() for char in clean_text(item.excerpt)):
                self.issue("empty_evidence", "evidence", item.id)
                continue
            if origin.kind == "synthetic":
                slug = origin.dataset_id.removeprefix("synthetic:")
                expected = f"synthetic:{slug}.json#{item.id}"
                if item.locator != expected or item.references:
                    self.issue("origin_mismatch", "evidence", item.id)
                    continue
            elif not item.locator.strip() or item.locator.startswith("synthetic:"):
                self.issue("origin_mismatch", "evidence", item.id)
                continue
            try:
                refs = tuple(_freeze_reference(ref) for ref in item.references)
            except (TypeError, ValueError, RecursionError):
                self.issue("invalid_reference", "evidence", item.id)
                continue
            self.evidence[item.id] = replace(item, references=refs)

    def evidence_ids(
        self,
        ids: tuple[str, ...],
        subject_id: str,
        revision: str,
        allowed: tuple[SourceType, ...],
        kind: str,
        record_id: str,
    ) -> tuple[str, ...] | None:
        if not ids:
            self.issue("missing_evidence", kind, record_id)
            return None
        valid = True
        for item_id in sorted(set(ids)):
            item = self.evidence.get(item_id)
            if not self.belongs(item_id):
                code = "origin_mismatch"
            elif item is None:
                code = "missing_evidence"
            elif item.subject_id != subject_id:
                code = "evidence_subject_mismatch"
            elif item.revision != revision:
                code = "evidence_revision_mismatch"
            elif item.source_type not in allowed:
                code = "evidence_type_mismatch"
            else:
                continue
            self.issue(code, kind, record_id, item_id)
            valid = False
        return tuple(sorted(set(ids))) if valid else None

    def load_entities(self) -> None:
        duplicates: dict[str, list[MaterialEntity]] = defaultdict(list)
        for entity in self.bundle.entities:
            duplicates[entity.id].append(entity)
        raw = {}
        for key, records in sorted(duplicates.items()):
            if not self.belongs(key):
                self.issue("origin_mismatch", "entity", key)
                continue
            if len({(e.entity_type, e.revision) for e in records}) != 1:
                self.issue("conflicting_entity", "entity", key)
                continue
            labels = sorted({e.label for e in records})
            if len(records) > 1:
                self.issue("duplicate_entity", "entity", key)
            if len(labels) > 1:
                self.issue("multiple_entity_labels", "entity", key)
            first = records[0]
            raw[key] = replace(
                first,
                label=labels[0],
                aliases=tuple(
                    sorted(
                        {alias for e in records for alias in e.aliases}
                        | set(labels[1:])
                    )
                ),
                evidence_ids=tuple(
                    sorted({eid for e in records for eid in e.evidence_ids})
                ),
            )
        self.load_evidence(raw)
        for entity in raw.values():
            if not (
                clean_text(entity.label)
                and entity.entity_type.strip()
                and entity.revision.strip()
            ):
                self.issue("invalid_entity", "entity", entity.id)
                continue
            evidence = self.evidence_ids(
                entity.evidence_ids,
                entity.id,
                entity.revision,
                (SourceType.ARTICLE, SourceType.FACT),
                "entity",
                entity.id,
            )
            if evidence is not None:
                self.entities[entity.id] = replace(
                    entity,
                    aliases=tuple(sorted(set(entity.aliases))),
                    evidence_ids=evidence,
                )
        self.evidence = {
            key: item
            for key, item in self.evidence.items()
            if item.subject_id in self.entities
        }

    def names(self) -> tuple[NameEntry, ...]:
        names: dict[str, set[str]] = defaultdict(set)
        for entity in self.entities.values():
            for name in (entity.label, *entity.aliases):
                if key := name_key(name):
                    names[key].add(entity.id)
        result = tuple(
            NameEntry(key, tuple(sorted(ids))) for key, ids in sorted(names.items())
        )
        for entry in result:
            if len(entry.entity_ids) > 1:
                self.issue(
                    "alias_collision", "entity", *entry.entity_ids, detail=entry.key
                )
        return result

    def checked_value(
        self,
        value: MaterialValue,
        expected: str,
        target_types: tuple[str, ...],
        kind: str,
        record_id: str,
    ) -> MaterialValue | None:
        if value.kind != expected:
            self.issue("value_type_mismatch", kind, record_id)
            return None
        if isinstance(value, EntityValue):
            if not self.belongs(value.entity_id):
                self.issue("origin_mismatch", kind, record_id, value.entity_id)
                return None
            target = self.entities.get(value.entity_id)
            if target is None:
                self.issue("unknown_related_entity", kind, record_id, value.entity_id)
                return None
            if target_types and target.entity_type not in target_types:
                self.issue(
                    "related_entity_type_mismatch", kind, record_id, value.entity_id
                )
                return None
        value = normalize_value(value)
        if isinstance(value, TextValue) and not value.text:
            self.issue("empty_value", kind, record_id)
            return None
        return value

    def qualifiers(
        self, raw: tuple[Qualifier, ...], parent: str, kind: str, record_id: str
    ) -> tuple[tuple[Qualifier, ...], QualifierKey] | None:
        values: dict[str, tuple[Qualifier, ValueKey]] = {}
        for qualifier in sorted(raw, key=_qualifier_sort_key):
            rule = self.mapping.qualifiers.get(qualifier.property_id)
            if (
                rule is None
                or not self.belongs(qualifier.property_id)
                or parent not in rule.parent_properties
            ):
                self.issue(
                    "unknown_qualifier", kind, record_id, detail=qualifier.property_id
                )
                return None
            value = self.checked_value(
                qualifier.value, rule.value_kind, (), kind, record_id
            )
            if value is None:
                return None
            key = value_key(value, case_insensitive=rule.case_insensitive_text)
            if previous := values.get(rule.semantic_id):
                if previous[1] != key:
                    prior = previous[0].value
                    code = (
                        "qualifier_precision_overlap"
                        if isinstance(prior, DateValue)
                        and isinstance(value, DateValue)
                        and dates_overlap(prior, value)
                        else "conflicting_qualifier"
                    )
                    self.issue(
                        code,
                        kind,
                        record_id,
                        detail=rule.semantic_id,
                    )
                    return None
                self.issue(
                    "duplicate_qualifier", kind, record_id, detail=rule.semantic_id
                )
            else:
                values[rule.semantic_id] = (Qualifier(rule.semantic_id, value), key)
        ordered = sorted(values.items())
        return (
            tuple(pair[0] for _, pair in ordered),
            tuple((key, pair[1]) for key, pair in ordered),
        )

    def load_contexts(
        self,
    ) -> tuple[
        dict[tuple[str, str], PropertyRule], dict[BaseKey, list[PropertyContext]]
    ]:
        raw: dict[tuple[str, str], list[PropertyContext]] = defaultdict(list)
        for context in self.bundle.properties:
            raw[context.subject_id, context.property_id].append(context)
        by_raw, by_base = {}, defaultdict(list)
        for key, contexts in sorted(raw.items()):
            subject_id, property_id = key
            subject = self.entities.get(subject_id)
            if property_id not in self.mapping.properties or not self.belongs(
                property_id
            ):
                self.issue("unknown_property", "property", *key)
                continue
            if subject is None:
                self.issue("property_subject_mismatch", "property", *key)
                continue
            if len(set(contexts)) != 1:
                self.issue("conflicting_property_context", "property", *key)
                continue
            context = contexts[0]
            if context.subject_revision != subject.revision:
                self.issue("revision_mismatch", "property", *key)
                continue
            rule = self.mapping.resolve(
                property_id, subject.entity_type, context.property_label
            )
            if rule is None:
                self.issue("property_semantics_mismatch", "property", *key)
                continue
            by_raw[key] = rule
            by_base[subject_id, rule.semantic_id, subject.revision].append(context)
        return by_raw, by_base

    def prepare_fact(
        self,
        fact: MaterialFact,
        rule: PropertyRule,
    ) -> tuple[_PreparedFact, QualifierKey] | None:
        value = self.checked_value(
            fact.value, rule.value_kind, rule.target_types, "fact", fact.id
        )
        qualifiers = self.qualifiers(fact.qualifiers, rule.semantic_id, "fact", fact.id)
        if value is None or qualifiers is None:
            return None
        source = replace(
            fact,
            evidence_ids=tuple(sorted(set(fact.evidence_ids))),
            qualifiers=tuple(sorted(fact.qualifiers, key=_qualifier_sort_key)),
        )
        return (
            _PreparedFact(
                source,
                value,
                value_key(value, case_insensitive=rule.case_insensitive_text),
                qualifiers[0],
            ),
            qualifiers[1],
        )

    def merge_facts(
        self,
        base: BaseKey,
        qualifier_key: QualifierKey,
        candidates: list[_PreparedFact],
        blocked: set[BaseKey],
    ) -> tuple[NormalizedFact, ...]:
        preferred = any(item.source.rank == "preferred" for item in candidates)
        values: dict[ValueKey, list[_PreparedFact]] = defaultdict(list)
        for item in candidates:
            fact = item.source
            if preferred and fact.rank != "preferred":
                self.issue("superseded_rank", "fact", fact.id)
                continue
            evidence = self.evidence_ids(
                fact.evidence_ids,
                fact.subject_id,
                fact.subject_revision,
                (SourceType.FACT, SourceType.ARTICLE),
                "fact",
                fact.id,
            )
            if evidence is None:
                blocked.add(base)
                continue
            values[item.value_key].append(item)
        result = []
        for _, equivalent in sorted(values.items()):
            first = equivalent[0]
            sources = tuple(item.source for item in equivalent)
            ids = tuple(
                sorted({key for source in sources for key in source.evidence_ids})
            )
            if len(sources) > 1:
                self.issue("duplicate_fact", "fact", *(source.id for source in sources))
            result.append(
                NormalizedFact(
                    base[0],
                    base[1],
                    base[2],
                    first.value,
                    first.value_key,
                    first.qualifiers,
                    qualifier_key,
                    first.source.rank,
                    ids,
                    sources,
                )
            )
        return tuple(result)

    def group_status(
        self,
        base: BaseKey,
        cardinality: str,
        facts: tuple[NormalizedFact, ...],
    ) -> GroupStatus:
        if len(facts) < 2:
            return "usable" if facts else "incomplete"
        ids = tuple(key for fact in facts for key in fact.source_fact_ids)
        values = [fact.value for fact in facts]
        units = {value.unit for value in values if isinstance(value, QuantityValue)}
        if len(units) > 1:
            self.issue("incompatible_units", "fact", *ids, detail=base[1])
            return "conflicting" if cardinality == "single" else "ambiguous"
        dates = [value for value in values if isinstance(value, DateValue)]
        overlap = any(
            dates_overlap(left, right) for left, right in combinations(dates, 2)
        )
        if cardinality == "single":
            if len(dates) == len(values) and all(
                dates_overlap(left, right) for left, right in combinations(dates, 2)
            ):
                self.issue("date_precision_overlap", "fact", *ids, detail=base[1])
                return "ambiguous"
            self.issue("single_value_conflict", "fact", *ids, detail=base[1])
            return "conflicting"
        if overlap:
            self.issue("date_precision_overlap", "fact", *ids, detail=base[1])
            return "ambiguous"
        return "usable"

    def check_overlapping_contexts(
        self, groups: list[NormalizedGroup]
    ) -> list[NormalizedGroup]:
        ambiguous = set()
        for (i, left), (j, right) in combinations(enumerate(groups), 2):
            if (
                left.cardinality != "single"
                or not left.facts
                or not right.facts
                or "usable" not in (left.status, right.status)
                or {fact.comparison_key for fact in left.facts}
                == {fact.comparison_key for fact in right.facts}
                or not _contexts_overlap(left, right)
            ):
                continue
            self.issue(
                "overlapping_qualifier_context",
                "fact",
                *(
                    key
                    for group in (left, right)
                    for fact in group.facts
                    for key in fact.source_fact_ids
                ),
                detail=left.property_id,
            )
            if left.status == "usable":
                ambiguous.add(i)
            if right.status == "usable":
                ambiguous.add(j)
        return [
            replace(group, status="ambiguous") if i in ambiguous else group
            for i, group in enumerate(groups)
        ]

    def groups(self) -> tuple[NormalizedGroup, ...]:
        by_raw, contexts = self.load_contexts()
        prepared: dict[BaseKey, dict[QualifierKey, list[_PreparedFact]]] = defaultdict(
            lambda: defaultdict(list)
        )
        blocked: set[BaseKey] = set()
        indexed = self.index(self.bundle.facts, "fact")
        for fact in self.bundle.facts:
            if fact.id in indexed or fact.rank == "deprecated":
                continue
            rule = by_raw.get((fact.subject_id, fact.property_id))
            subject = self.entities.get(fact.subject_id)
            if rule and subject and fact.subject_revision == subject.revision:
                blocked.add((subject.id, rule.semantic_id, subject.revision))
        for fact in indexed.values():
            subject = self.entities.get(fact.subject_id)
            if fact.rank == "deprecated":
                self.issue("deprecated_fact", "fact", fact.id)
                continue
            if subject is None:
                self.issue("unknown_subject", "fact", fact.id, fact.subject_id)
                continue
            if fact.property_id not in self.mapping.properties or not self.belongs(
                fact.property_id
            ):
                self.issue("unknown_property", "fact", fact.id, detail=fact.property_id)
                continue
            rule = by_raw.get((fact.subject_id, fact.property_id))
            if rule is None:
                self.issue("missing_property_context", "fact", fact.id)
                expected = self.mapping.resolve(fact.property_id, subject.entity_type)
                if expected is not None:
                    blocked.add((subject.id, expected.semantic_id, subject.revision))
                continue
            base = (subject.id, rule.semantic_id, subject.revision)
            if fact.subject_revision != subject.revision:
                self.issue("revision_mismatch", "fact", fact.id)
                continue
            item = self.prepare_fact(fact, rule)
            if item is None:
                blocked.add(base)
                continue
            prepared[base][item[1]].append(item[0])
        result = []
        for base, raw_contexts in sorted(contexts.items()):
            cardinality = raw_contexts[0].cardinality
            raw_ids = tuple(sorted({context.property_id for context in raw_contexts}))
            kinds = {by_raw[(base[0], key)].value_kind for key in raw_ids}
            if len(kinds) != 1 or any(
                context.cardinality != cardinality for context in raw_contexts
            ):
                self.issue(
                    "conflicting_property_context", "property", base[0], *raw_ids
                )
                blocked.add(base)
            if not all(context.complete for context in raw_contexts):
                blocked.add(base)
            groups = []
            qualifier_groups = prepared.get(base) or {(): []}
            for qualifier_key, candidates in sorted(qualifier_groups.items()):
                facts = self.merge_facts(base, qualifier_key, candidates, blocked)
                status = self.group_status(base, cardinality, facts)
                qualifiers = (
                    facts[0].qualifiers
                    if facts
                    else (candidates[0].qualifiers if candidates else ())
                )
                groups.append(
                    NormalizedGroup(
                        *base,
                        qualifiers,
                        qualifier_key,
                        tuple(raw_contexts),
                        cardinality,
                        True,
                        status,
                        facts,
                    )
                )
            if base in blocked or not any(group.facts for group in groups):
                self.issue("incomplete_property", "property", base[0], *raw_ids)
                rejected = tuple(
                    key
                    for group in groups
                    for fact in group.facts
                    for key in fact.source_fact_ids
                )
                if rejected:
                    self.issue("incomplete_group", "fact", *rejected, detail=base[1])
                groups = [
                    replace(
                        group,
                        complete=False,
                        status="incomplete"
                        if group.status == "usable"
                        else group.status,
                    )
                    for group in groups
                ]
            result.extend(self.check_overlapping_contexts(groups))
        return tuple(result)

    def relations(
        self, groups: tuple[NormalizedGroup, ...]
    ) -> tuple[tuple[NormalizedGroup, ...], tuple[NormalizedRelation, ...], set[str]]:
        adjacency: dict[str, set[str]] = defaultdict(set)
        edges = []
        for group in groups:
            if group.status != "usable":
                continue
            for fact in group.facts:
                if isinstance(fact.value, EntityValue):
                    adjacency[fact.subject_id].add(fact.value.entity_id)
                    edges.append(NormalizedRelation(fact.value.entity_id, fact))
        root = self.bundle.topic.root_entity_id
        reachable: set[str] = set()
        if root in self.entities:
            reachable = _reachable(root, adjacency)
        else:
            self.issue("missing_root_entity", "entity", root)
        result = []
        for group in groups:
            if group.status == "usable" and group.subject_id not in reachable:
                self.issue(
                    "unreachable_subject",
                    "fact",
                    *(key for fact in group.facts for key in fact.source_fact_ids),
                )
                group = replace(group, status="unreachable")
            result.append(group)
        return (
            tuple(result),
            tuple(edge for edge in edges if edge.subject_id in reachable),
            reachable,
        )

    def images(self, reachable: set[str]) -> tuple[NormalizedImage, ...]:
        result = []
        for image in self.index(self.bundle.images, "image").values():
            entity = self.entities.get(image.entity_id)
            if entity is None:
                self.issue("unknown_image_entity", "image", image.id, image.entity_id)
                continue
            if image.entity_revision != entity.revision:
                self.issue("revision_mismatch", "image", image.id)
                continue
            evidence = self.evidence_ids(
                image.evidence_ids,
                entity.id,
                entity.revision,
                (SourceType.IMAGE,),
                "image",
                image.id,
            )
            qualifiers = self.qualifiers(image.qualifiers, "image", "image", image.id)
            if not image.license.strip() or not image.author.strip():
                self.issue("missing_image_attribution", "image", image.id)
                continue
            if entity.id not in reachable:
                self.issue("unreachable_image", "image", image.id, entity.id)
                continue
            if evidence is not None and qualifiers is not None:
                result.append(
                    NormalizedImage(
                        replace(
                            image,
                            evidence_ids=evidence,
                            qualifiers=tuple(
                                sorted(image.qualifiers, key=_qualifier_sort_key)
                            ),
                        ),
                        qualifiers[0],
                    )
                )
        return tuple(result)

    def pools(self, names: tuple[NameEntry, ...]) -> tuple[NormalizedPool, ...]:
        collisions = [name for name in names if len(name.entity_ids) > 1]
        ambiguous = {key for name in collisions for key in name.entity_ids}
        result = []
        for pool in self.index(self.bundle.pools, "pool").values():
            ids = set()
            for key in sorted(pool.entity_ids):
                entity = self.entities.get(key)
                if entity is None:
                    self.issue("unknown_pool_entity", "pool", pool.id, key)
                elif entity.entity_type != pool.entity_type:
                    self.issue("pool_type_mismatch", "pool", pool.id, key)
                elif key in ids:
                    self.issue("duplicate_pool_member", "pool", pool.id, key)
                else:
                    ids.add(key)
            overlapping = ids & ambiguous
            if overlapping:
                self.issue("pool_alias_collision", "pool", pool.id, *overlapping)
            adjacency: dict[str, set[str]] = defaultdict(set)
            for name in collisions:
                members = ids.intersection(name.entity_ids)
                for key in members:
                    adjacency[key].update(members - {key})
            remaining, count = set(ids), 0
            while remaining:
                remaining -= _reachable(min(remaining), adjacency)
                count += 1
            if count < 4:
                self.issue("insufficient_pool", "pool", pool.id, detail=str(count))
            result.append(
                NormalizedPool(
                    pool.id,
                    pool.entity_type,
                    tuple(sorted(ids)),
                    count,
                    tuple(sorted(overlapping)),
                )
            )
        return tuple(result)

    def run(self) -> NormalizationResult:
        if self.valid_origin():
            self.load_entities()
            names = self.names()
            groups, relations, reachable = self.relations(self.groups())
            images = self.images(reachable)
            pools = self.pools(names)
        else:
            names, groups, relations, images, pools, reachable = (
                (),
                (),
                (),
                (),
                (),
                set(),
            )
        snapshot = NormalizedSnapshot(
            self.bundle.schema_version,
            self.bundle.topic,
            self.bundle.origin,
            tuple(self.entities.values()),
            tuple(self.evidence.values()),
            groups,
            relations,
            tuple(sorted(reachable)),
            images,
            pools,
            names,
        )
        facts = snapshot.facts
        usable_sources = sum(len(fact.sources) for fact in facts)
        if len(facts) < 25:
            self.issue(
                "limited_facts",
                "snapshot",
                self.bundle.topic.id,
                detail=str(len(facts)),
            )
        if not images:
            self.issue("no_usable_images", "snapshot", self.bundle.topic.id)
        if not pools:
            self.issue("no_pools", "snapshot", self.bundle.topic.id)
        return NormalizationResult(
            snapshot,
            NormalizationReport(
                len(self.bundle.facts),
                len(facts),
                usable_sources - len(facts),
                len(self.bundle.facts) - usable_sources,
                len(self.bundle.images),
                len(images),
                tuple(sorted(set(self.issues))),
            ),
        )


def normalize_materials(
    bundle: MaterialsBundle, mapping: PropertyMapping | None = None
) -> NormalizationResult:
    """Normalize the supplied snapshot and report rejected evidence, without I/O."""
    if mapping is None:
        mapping = fixture_property_mapping(bundle.origin.dataset_id)
    return _Normalizer(bundle, mapping).run()
