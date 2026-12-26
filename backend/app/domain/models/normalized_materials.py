"""Immutable, provider-independent generation input and diagnostics."""

from dataclasses import dataclass
from typing import Literal

from backend.app.domain.models.generation_materials import (
    EntityValue,
    MaterialEntity,
    MaterialEvidence,
    MaterialFact,
    MaterialImage,
    MaterialOrigin,
    MaterialTopic,
    MaterialValue,
    PropertyContext,
    Qualifier,
)
from backend.app.domain.models.material_values import QualifierKey, ValueKey

type GroupStatus = Literal[
    "usable", "incomplete", "conflicting", "ambiguous", "unreachable"
]


@dataclass(frozen=True, slots=True)
class NormalizedFact:
    subject_id: str
    property_id: str
    subject_revision: str
    value: MaterialValue
    comparison_key: ValueKey
    qualifiers: tuple[Qualifier, ...]
    qualifier_key: QualifierKey
    rank: Literal["normal", "preferred", "deprecated"]
    evidence_ids: tuple[str, ...]
    sources: tuple[MaterialFact, ...]

    @property
    def source_fact_ids(self) -> tuple[str, ...]:
        return tuple(fact.id for fact in self.sources)

    @property
    def source_property_ids(self) -> tuple[str, ...]:
        return tuple(sorted({fact.property_id for fact in self.sources}))


@dataclass(frozen=True, slots=True)
class NormalizedGroup:
    subject_id: str
    property_id: str
    subject_revision: str
    qualifiers: tuple[Qualifier, ...]
    qualifier_key: QualifierKey
    source_contexts: tuple[PropertyContext, ...]
    cardinality: Literal["single", "multiple"]
    complete: bool
    status: GroupStatus
    facts: tuple[NormalizedFact, ...]

    @property
    def source_property_ids(self) -> tuple[str, ...]:
        return tuple(sorted({context.property_id for context in self.source_contexts}))


@dataclass(frozen=True, slots=True)
class NormalizedRelation:
    target_id: str
    fact: NormalizedFact

    @property
    def subject_id(self) -> str:
        if self.target_id == self.fact.subject_id and isinstance(
            self.fact.value, EntityValue
        ):
            return self.fact.value.entity_id
        return self.fact.subject_id


@dataclass(frozen=True, slots=True)
class NormalizedImage:
    source: MaterialImage
    qualifiers: tuple[Qualifier, ...]


@dataclass(frozen=True, slots=True)
class NameEntry:
    key: str
    entity_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NormalizedPool:
    id: str
    entity_type: str
    entity_ids: tuple[str, ...]
    potential_distinct_count: int
    ambiguous_entity_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NormalizedSnapshot:
    schema_version: Literal[1]
    topic: MaterialTopic
    origin: MaterialOrigin
    entities: tuple[MaterialEntity, ...]
    evidence: tuple[MaterialEvidence, ...]
    groups: tuple[NormalizedGroup, ...]
    relations: tuple[NormalizedRelation, ...]
    reachable_entity_ids: tuple[str, ...]
    images: tuple[NormalizedImage, ...]
    pools: tuple[NormalizedPool, ...]
    names: tuple[NameEntry, ...]

    @property
    def facts(self) -> tuple[NormalizedFact, ...]:
        return tuple(
            fact
            for group in self.groups
            if group.status == "usable"
            for fact in group.facts
        )

    @property
    def alias_collisions(self) -> tuple[NameEntry, ...]:
        return tuple(name for name in self.names if len(name.entity_ids) > 1)


@dataclass(frozen=True, slots=True, order=True)
class NormalizationIssue:
    code: str
    record_type: str
    record_ids: tuple[str, ...]
    detail: str = ""


@dataclass(frozen=True, slots=True)
class NormalizationReport:
    input_facts: int
    usable_facts: int
    merged_duplicates: int
    rejected_facts: int
    input_images: int
    usable_images: int
    issues: tuple[NormalizationIssue, ...]

    @property
    def rejected_images(self) -> int:
        return self.input_images - self.usable_images


@dataclass(frozen=True, slots=True)
class NormalizationResult:
    snapshot: NormalizedSnapshot
    report: NormalizationReport
