"""Immutable question candidates before persistence and package composition."""

from dataclasses import dataclass, field
from typing import Literal

from backend.app.domain.enums import Difficulty, QuestionType
from backend.app.domain.models.generation_materials import (
    EntityValue,
    MaterialOrigin,
    MaterialValue,
)
from backend.app.domain.models.material_values import (
    QualifierKey,
    ValueKey,
    name_key,
    value_key,
)
from backend.app.domain.models.normalized_materials import (
    NormalizedFact,
    NormalizedImage,
    NormalizedRelation,
)

type OptionMethod = Literal[
    "fact", "image", "entity_pool", "text_fact", "date_offset", "quantity_offset"
]


@dataclass(frozen=True, slots=True)
class OptionProvenance:
    method: OptionMethod
    evidence_ids: tuple[str, ...] = ()
    source_fact_ids: tuple[str, ...] = ()
    pool_ids: tuple[str, ...] = ()
    entity_revision: str | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class CandidateOption:
    id: str
    text: str
    value: MaterialValue
    comparison_key: ValueKey
    provenance: OptionProvenance


@dataclass(frozen=True, slots=True)
class SemanticGoal:
    subject_id: str
    property_id: str
    qualifier_key: QualifierKey
    answer_key: ValueKey
    source_fact_ids: tuple[str, ...]
    context_entity_ids: tuple[str, ...] = ()
    # Evidence is provenance, not a different knowledge target.
    evidence_ids: tuple[str, ...] = field(default=(), compare=False)


@dataclass(frozen=True, slots=True)
class QuestionCandidate:
    id: str
    topic_id: str
    template_id: str
    type: QuestionType
    text: str
    options: tuple[CandidateOption, ...]
    correct_option_id: str
    explanation: str
    difficulty: Difficulty
    relation_path: tuple[NormalizedRelation, ...]
    semantic_goal: SemanticGoal
    origin: MaterialOrigin
    schema_version: Literal[1]
    fact: NormalizedFact | None = None
    image_source_id: str | None = None
    image: NormalizedImage | None = None

    def __post_init__(self) -> None:
        if len(self.options) != 4 or len({option.id for option in self.options}) != 4:
            raise ValueError("Four distinct options are required")
        if len({name_key(option.text) for option in self.options}) != 4:
            raise ValueError("Option labels must be distinct")
        if len({option.comparison_key for option in self.options}) != 4:
            raise ValueError("Option values must be distinct")
        correct = next(
            (o for o in self.options if o.id == self.correct_option_id), None
        )
        if correct is None or correct.comparison_key != self.semantic_goal.answer_key:
            raise ValueError("Correct option must match the semantic goal")
        if self.type == QuestionType.MULTIPLE_CHOICE and self.fact is None:
            raise ValueError("Text question requires a supported fact")
        if self.fact is not None and (
            correct.value != self.fact.value
            or correct.comparison_key != self.fact.comparison_key
            or self.fact.subject_id != self.semantic_goal.subject_id
            or self.fact.property_id != self.semantic_goal.property_id
            or self.fact.qualifier_key != self.semantic_goal.qualifier_key
            or self.fact.source_fact_ids != self.semantic_goal.source_fact_ids
        ):
            raise ValueError(
                "Correct option and semantic goal must match the supported fact"
            )
        if any(
            not option.text.strip() or option.value.kind != correct.value.kind
            for option in self.options
        ):
            raise ValueError(
                "All options must have the supported value type and a label"
            )
        Difficulty(self.difficulty)
        if self.type == QuestionType.IMAGE_GUESS:
            if self.image is None or self.image_source_id != self.image.source.id:
                raise ValueError("Image question requires its material image")
            source = self.image.source
            if (
                self.fact is not None
                or not isinstance(correct.value, EntityValue)
                or correct.value.entity_id != source.entity_id
                or self.semantic_goal.subject_id != source.entity_id
                or self.semantic_goal.property_id != "image_identity"
                or correct.provenance.method != "image"
                or correct.provenance.entity_revision != source.entity_revision
                or not source.evidence_ids
                or not set(source.evidence_ids) <= set(correct.provenance.evidence_ids)
                or not set(source.evidence_ids) <= set(self.semantic_goal.evidence_ids)
                or any(
                    not isinstance(option.value, EntityValue)
                    or option.comparison_key != value_key(option.value)
                    for option in self.options
                )
            ):
                raise ValueError(
                    "Image answer and evidence must match the depicted entity"
                )
            if (
                self.relation_path
                and self.relation_path[-1].target_id != source.entity_id
            ):
                raise ValueError("Image path must reach the depicted entity")

    @property
    def correct_value(self) -> MaterialValue:
        return next(
            option.value
            for option in self.options
            if option.id == self.correct_option_id
        )

    @property
    def subject_id(self) -> str:
        return self.semantic_goal.subject_id

    @property
    def source_fact_ids(self) -> tuple[str, ...]:
        return self.semantic_goal.source_fact_ids

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        correct = next(
            option for option in self.options if option.id == self.correct_option_id
        )
        return tuple(
            sorted(
                {
                    *(self.fact.evidence_ids if self.fact is not None else ()),
                    *correct.provenance.evidence_ids,
                    *(
                        key
                        for edge in self.relation_path
                        for key in edge.fact.evidence_ids
                    ),
                }
            )
        )


@dataclass(frozen=True, slots=True, order=True)
class GenerationIssue:
    code: str
    subject_id: str
    property_id: str
    source_fact_ids: tuple[str, ...]
    template_id: str = ""
    detail: str = ""


@dataclass(frozen=True, slots=True)
class TextGenerationReport:
    considered_facts: int
    applicable_templates: int
    template_applications: int
    generated_candidates: int
    rejected_candidates: int
    skipped_groups: tuple[tuple[str, int], ...]
    by_property: tuple[tuple[str, int], ...]
    by_value_kind: tuple[tuple[str, int], ...]
    by_difficulty: tuple[tuple[int, int], ...]
    root_questions: int
    related_questions: int
    issues: tuple[GenerationIssue, ...]


@dataclass(frozen=True, slots=True)
class TextGenerationResult:
    candidates: tuple[QuestionCandidate, ...]
    report: TextGenerationReport


@dataclass(frozen=True, slots=True)
class ImageGenerationReport:
    considered_images: int
    generated_candidates: int
    rejected_images: int
    considered_unique_entities: int
    unique_image_entities: int
    by_entity_type: tuple[tuple[str, int], ...]
    by_difficulty: tuple[tuple[int, int], ...]
    issues: tuple[GenerationIssue, ...]


@dataclass(frozen=True, slots=True)
class ImageGenerationResult:
    candidates: tuple[QuestionCandidate, ...]
    report: ImageGenerationReport
