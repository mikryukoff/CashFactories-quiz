"""Provider-independent input snapshots for question generation."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal, Protocol

from backend.app.domain.enums import SourceType


@dataclass(frozen=True, slots=True)
class EntityValue:
    kind: Literal["entity"]
    entity_id: str


@dataclass(frozen=True, slots=True)
class DateValue:
    kind: Literal["date"]
    value: str
    precision: Literal["year", "month", "day"]

    def __post_init__(self) -> None:
        length = {"year": 4, "month": 7, "day": 10}[self.precision]
        if len(self.value) != length:
            raise ValueError("Date precision differs from value")
        suffix = {"year": "-01-01", "month": "-01", "day": ""}[self.precision]
        parsed = date.fromisoformat(self.value + suffix)
        if parsed.isoformat()[:length] != self.value:
            raise ValueError("Date must use ISO format")


@dataclass(frozen=True, slots=True)
class QuantityValue:
    kind: Literal["quantity"]
    amount: Decimal
    unit: str

    def __post_init__(self) -> None:
        if not self.amount.is_finite() or not self.unit.strip():
            raise ValueError("Quantity requires a finite amount and unit")


@dataclass(frozen=True, slots=True)
class TextValue:
    kind: Literal["text"]
    text: str


type MaterialValue = EntityValue | DateValue | QuantityValue | TextValue


@dataclass(frozen=True, slots=True)
class MaterialOrigin:
    kind: Literal["synthetic", "real"]
    provider: str
    dataset_id: str
    revision: str


@dataclass(frozen=True, slots=True)
class MaterialTopic:
    id: str
    root_entity_id: str
    title: str
    description: str
    category: str


@dataclass(frozen=True, slots=True)
class MaterialEntity:
    id: str
    label: str
    entity_type: str
    aliases: tuple[str, ...]
    revision: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MaterialEvidence:
    id: str
    source_type: SourceType
    locator: str
    subject_id: str
    revision: str
    excerpt: str
    author: str | None = None
    license: str | None = None
    references: tuple[Mapping[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class Qualifier:
    property_id: str
    value: MaterialValue


@dataclass(frozen=True, slots=True)
class MaterialFact:
    id: str
    subject_id: str
    property_id: str
    value: MaterialValue
    subject_revision: str
    evidence_ids: tuple[str, ...]
    qualifiers: tuple[Qualifier, ...] = ()
    rank: Literal["normal", "preferred", "deprecated"] = "normal"


@dataclass(frozen=True, slots=True)
class PropertyContext:
    subject_id: str
    property_id: str
    property_label: str
    cardinality: Literal["single", "multiple"]
    complete: bool
    subject_revision: str


@dataclass(frozen=True, slots=True)
class EntityPool:
    id: str
    entity_type: str
    entity_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MaterialImage:
    id: str
    entity_id: str
    entity_revision: str
    evidence_ids: tuple[str, ...]
    resource: str
    sha256: str
    mime: str
    width: int
    height: int
    license: str
    author: str
    qualifiers: tuple[Qualifier, ...] = ()


@dataclass(frozen=True, slots=True)
class MaterialsBundle:
    schema_version: Literal[1]
    topic: MaterialTopic
    origin: MaterialOrigin
    entities: tuple[MaterialEntity, ...]
    facts: tuple[MaterialFact, ...]
    properties: tuple[PropertyContext, ...]
    images: tuple[MaterialImage, ...]
    pools: tuple[EntityPool, ...]
    evidence: tuple[MaterialEvidence, ...]


class MaterialsProvider(Protocol):
    """Return a snapshot with raw evidence and provider-specific opaque IDs.

    Entity-valued facts describe graph edges. Evidence IDs resolve within
    the snapshot. Semantic completeness and consistency are checked later.
    """

    async def list_topics(self) -> tuple[MaterialTopic, ...]: ...

    async def load(self, topic_id: str) -> MaterialsBundle: ...

    async def read_image(self, image: MaterialImage) -> bytes: ...
