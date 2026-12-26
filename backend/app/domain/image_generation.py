"""Generate image identity candidates from confirmed material snapshots."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from random import Random

from backend.app.domain.enums import Difficulty, QuestionType, SourceType
from backend.app.domain.generation_paths import confirmed_paths
from backend.app.domain.material_provenance import (
    evidence_belongs,
    origin_matches,
    record_belongs,
)
from backend.app.domain.models.generation_materials import EntityValue
from backend.app.domain.models.material_values import value_key
from backend.app.domain.models.normalized_materials import (
    NormalizedImage,
    NormalizedSnapshot,
)
from backend.app.domain.models.question_candidate import (
    GenerationIssue,
    ImageGenerationReport,
    ImageGenerationResult,
    OptionProvenance,
    QuestionCandidate,
    SemanticGoal,
)
from backend.app.domain.question_distractors import (
    DistractorGenerator,
    entity_label,
    evidence_matches,
    make_option,
    prompt_contains_name,
    quote,
    select_three_distractors,
    stable_id,
)

_IDENTITY_PROPERTY = "image_identity"


@dataclass(frozen=True, slots=True)
class ImageTemplate:
    id: str
    entity_type: str
    question: str
    answer_label: str
    difficulty: Difficulty
    link_property: str


IMAGE_TEMPLATES = (
    ImageTemplate(
        "image.instrument",
        "instrument",
        "Какое навигационное средство изображено на иллюстрации?",
        "навигационное средство",
        Difficulty.MEDIUM,
        "created_instrument",
    ),
    ImageTemplate(
        "image.artwork",
        "artwork",
        "Какое произведение искусства представлено на иллюстрации?",
        "произведение искусства",
        Difficulty.EASY,
        "companion_work",
    ),
    ImageTemplate(
        "image.prop",
        "prop",
        "Какой предмет реквизита изображён на иллюстрации?",
        "предмет реквизита",
        Difficulty.MEDIUM,
        "film_prop",
    ),
)


PORTRAIT = ImageTemplate(
    "image.portrait",
    "person",
    "Кто изображён на портрете?",
    "портрет",
    Difficulty.EASY,
    "",
)


def image_templates(snapshot: NormalizedSnapshot) -> tuple[ImageTemplate, ...]:
    if snapshot.origin.kind == "real":
        return (*IMAGE_TEMPLATES, PORTRAIT)
    return IMAGE_TEMPLATES


def valid_link(template: ImageTemplate, prop: str) -> bool:
    if template == PORTRAIT:
        return prop in {
            "father",
            "mother",
            "spouse",
            "sibling",
            "director",
            "creator",
            "cast",
        }
    return template.link_property == prop


def image_explanation(template: ImageTemplate, label: str) -> str:
    if template == PORTRAIT:
        return (
            f"На портрете — {label}. Источник изображения указан в материалах ответа."
        )
    return (
        f"На иллюстрации представлен объект {quote(label)} "
        f"({template.answer_label}). "
        "Идентификация подтверждена материалом выбранной темы."
    )


class _ImageGenerator:
    def __init__(self, snapshot: NormalizedSnapshot, seed: int) -> None:
        self.snapshot = snapshot
        self.seed = seed
        self.distractors = DistractorGenerator(snapshot)
        self.paths = confirmed_paths(snapshot, self.distractors)
        self.templates = {
            template.entity_type: template for template in image_templates(snapshot)
        }
        self.issues: list[GenerationIssue] = []
        self.image_ids = Counter(image.source.id for image in snapshot.images)
        self.hash_entities: dict[str, set[str]] = defaultdict(set)
        self.resource_hashes: dict[str, set[str]] = defaultdict(set)
        self.evidence_hashes: dict[str, set[str]] = defaultdict(set)
        for image in snapshot.images:
            source = image.source
            digest = source.sha256.lower()
            self.hash_entities[digest].add(source.entity_id)
            self.resource_hashes[source.resource].add(digest)
            for key in source.evidence_ids:
                self.evidence_hashes[key].add(digest)

    def reject(
        self, code: str, image: NormalizedImage, template_id: str = "", detail: str = ""
    ) -> None:
        source = image.source
        self.issues.append(
            GenerationIssue(
                code,
                source.entity_id,
                _IDENTITY_PROPERTY,
                (),
                template_id,
                f"image_source_id={source.id}" + (f" | {detail}" if detail else ""),
            )
        )

    def image_problem(self, image: NormalizedImage) -> str | None:
        source = image.source
        origin = self.snapshot.origin
        if (
            not origin_matches(
                origin, self.snapshot.topic, self.snapshot.schema_version
            )
            or not record_belongs(origin, source.id)
            or not record_belongs(origin, source.entity_id)
        ):
            return "origin_mismatch"
        entity = self.distractors.entities.get(source.entity_id)
        if entity is None:
            return "image_entity_mismatch"
        if (
            not source.entity_revision.strip()
            or source.entity_revision != entity.revision
        ):
            return "revision_mismatch"
        if not source.evidence_ids:
            return "missing_image_evidence"
        for key in source.evidence_ids:
            proof = self.distractors.evidence.get(key)
            if proof is None:
                return "missing_image_evidence"
            if proof.subject_id != source.entity_id:
                return "image_entity_mismatch"
            if proof.revision != source.entity_revision:
                return "revision_mismatch"
            if not evidence_belongs(origin, proof):
                return "origin_mismatch"
            if proof.source_type != SourceType.IMAGE:
                return "image_evidence_type_mismatch"
        if not evidence_matches(
            self.distractors.evidence,
            source.evidence_ids,
            source.entity_id,
            source.entity_revision,
            allowed_types=(SourceType.IMAGE,),
            origin=origin,
        ):
            return "missing_image_evidence"
        if not self.distractors.entity_supported(entity):
            return "missing_entity_evidence"
        if not source.author.strip() or not source.license.strip():
            return "missing_attribution"
        if (
            not source.resource.strip()
            or not re.fullmatch(r"[0-9a-fA-F]{64}", source.sha256)
            or not source.mime.startswith("image/")
            or source.width <= 0
            or source.height <= 0
        ):
            return "invalid_image_metadata"
        if (
            source.qualifiers
            or image.qualifiers
            or self.image_ids[source.id] != 1
            or len(self.hash_entities[source.sha256.lower()]) != 1
            or len(self.resource_hashes[source.resource]) != 1
            or any(len(self.evidence_hashes[key]) != 1 for key in source.evidence_ids)
        ):
            return "ambiguous_image_context"
        return None

    def candidate(self, image: NormalizedImage) -> QuestionCandidate | None:
        source = image.source
        if problem := self.image_problem(image):
            self.reject(problem, image)
            return None
        entity = self.distractors.entities[source.entity_id]
        template = self.templates.get(entity.entity_type)
        if template is None:
            self.reject(
                "unsupported_image_entity_type", image, detail=entity.entity_type
            )
            return None
        path = self.paths.get(entity.id)
        if path is None:
            self.reject("missing_relation_path", image, template.id)
            return None
        if path and not valid_link(template, path[-1].fact.property_id):
            self.reject("ambiguous_image_context", image, template.id)
            return None
        if entity.id in self.distractors.ambiguous_ids:
            self.reject("conflicting_option_names", image, template.id)
            return None
        label = entity_label(entity)
        if prompt_contains_name(template.question, self.distractors.names[entity.id]):
            self.reject("answer_in_prompt", image, template.id)
            return None
        if not label.strip():
            self.reject("conflicting_option_names", image, template.id)
            return None
        value = EntityValue("entity", entity.id)
        key = value_key(value)
        origin = self.snapshot.origin
        candidate_id = stable_id(
            "question",
            self.snapshot.topic.id,
            origin.kind,
            origin.provider,
            origin.dataset_id,
            origin.revision,
            self.snapshot.schema_version,
            template.id,
            entity.id,
            entity.revision,
            source.id,
        )
        answer_evidence = tuple(sorted({*source.evidence_ids, *entity.evidence_ids}))
        goal = SemanticGoal(
            entity.id,
            _IDENTITY_PROPERTY,
            (),
            key,
            tuple(sorted({key for edge in path for key in edge.fact.source_fact_ids})),
            (self.snapshot.topic.root_entity_id,),
            evidence_ids=tuple(
                sorted(
                    {
                        *answer_evidence,
                        *(key for edge in path for key in edge.fact.evidence_ids),
                    }
                )
            ),
        )
        correct = make_option(
            candidate_id,
            value,
            key,
            label,
            OptionProvenance("image", answer_evidence, entity_revision=entity.revision),
        )
        alternatives = self.distractors.comparable_entity_options(
            candidate_id,
            entity,
            (template.entity_type,),
            excluded_entity_ids={entity.id},
            excluded_names=set(self.distractors.names[entity.id]),
        )
        rng = Random(f"{self.seed}:{candidate_id}")
        selected = select_three_distractors(alternatives, correct, rng)
        if selected.reason is not None:
            self.reject(selected.reason, image, template.id, selected.detail)
            return None
        options = [correct, *selected.options]
        rng.shuffle(options)
        explanation = image_explanation(template, label)
        return QuestionCandidate(
            id=candidate_id,
            topic_id=self.snapshot.topic.id,
            template_id=template.id,
            type=QuestionType.IMAGE_GUESS,
            text=template.question,
            options=tuple(options),
            correct_option_id=correct.id,
            explanation=explanation,
            difficulty=Difficulty(min(3, int(template.difficulty) + len(path))),
            relation_path=path,
            semantic_goal=goal,
            origin=origin,
            schema_version=self.snapshot.schema_version,
            image_source_id=source.id,
            image=image,
        )

    def run(self) -> ImageGenerationResult:
        images = sorted(self.snapshot.images, key=lambda image: image.source.id)
        candidates = tuple(
            candidate
            for image in images
            if (candidate := self.candidate(image)) is not None
        )
        if not images:
            self.issues.append(
                GenerationIssue(
                    "no_usable_images",
                    self.snapshot.topic.root_entity_id,
                    _IDENTITY_PROPERTY,
                    (),
                )
            )
        types = Counter(
            self.distractors.entities[candidate.subject_id].entity_type
            for candidate in candidates
        )
        difficulties = Counter(int(candidate.difficulty) for candidate in candidates)
        return ImageGenerationResult(
            candidates,
            ImageGenerationReport(
                considered_images=len(images),
                generated_candidates=len(candidates),
                rejected_images=len(images) - len(candidates),
                considered_unique_entities=len(
                    {image.source.entity_id for image in images}
                ),
                unique_image_entities=len(
                    {candidate.subject_id for candidate in candidates}
                ),
                by_entity_type=tuple(
                    (key, types[key]) for key in sorted(self.templates)
                ),
                by_difficulty=tuple(
                    (level, difficulties[level]) for level in (1, 2, 3)
                ),
                issues=tuple(sorted(self.issues)),
            ),
        )


def generate_image_candidates(
    snapshot: NormalizedSnapshot, *, seed: int = 42
) -> ImageGenerationResult:
    """Generate text-option visual candidates without reading image bytes."""
    return _ImageGenerator(snapshot, seed).run()
