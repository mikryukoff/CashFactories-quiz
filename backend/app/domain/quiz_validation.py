"""Validate an assembled package against the original normalized snapshot.

The validator checks submitted contents without generating another package or
depending on the seed. Shared rendering and alternative policies define the
supported vocabulary, while membership and provenance are checked anew.
"""

import re

from backend.app.domain.enums import Difficulty, QuestionType, SourceType
from backend.app.domain.generation_paths import confirmed_paths
from backend.app.domain.image_generation import IMAGE_TEMPLATES
from backend.app.domain.material_provenance import origin_matches
from backend.app.domain.models.generation_materials import EntityValue
from backend.app.domain.models.material_values import name_key, value_key
from backend.app.domain.models.normalized_materials import NormalizedSnapshot
from backend.app.domain.models.question_candidate import (
    CandidateOption,
    OptionProvenance,
    QuestionCandidate,
    SemanticGoal,
)
from backend.app.domain.question_deduplication import deduplicate_candidates
from backend.app.domain.question_distractors import (
    DistractorGenerator,
    entity_label,
    evidence_matches,
    make_option,
    prompt_contains_name,
    quote,
    render_value,
)
from backend.app.domain.quiz_generation import (
    PACKAGE_SIZE,
    QUESTIONS_PER_QUIZ,
    QUIZ_COUNT,
    QuizPackage,
)
from backend.app.domain.text_generation import (
    answer_context,
    answer_in_prompt,
    render_text_question,
    text_difficulty,
)
from backend.app.domain.text_templates import TEXT_TEMPLATES


class PackageValidationError(ValueError):
    def __init__(self, code: str, question_id: str | None = None) -> None:
        self.code = code
        self.question_id = question_id
        super().__init__(f"{code}: {question_id}" if question_id else code)


class _PackageValidator:
    def __init__(self, snapshot: NormalizedSnapshot) -> None:
        self.snapshot = snapshot
        self.rules = DistractorGenerator(snapshot)
        self.paths = confirmed_paths(snapshot, self.rules)
        self.text_templates = {t.id: t for t in TEXT_TEMPLATES}
        self.image_templates = {t.id: t for t in IMAGE_TEMPLATES}

    def check(self, question: QuestionCandidate) -> None:
        def require(condition: bool, code: str) -> None:
            if not condition:
                raise PackageValidationError(code, question.id)

        require(
            question.topic_id == self.snapshot.topic.id
            and question.origin == self.snapshot.origin
            and question.schema_version == self.snapshot.schema_version,
            "snapshot_mismatch",
        )
        require(
            bool(
                question.id.strip()
                and question.text.strip()
                and question.explanation.strip()
            )
            and type(question.difficulty) in (int, Difficulty)
            and question.difficulty in (1, 2, 3),
            "invalid_question",
        )
        require(
            len(question.options) == 4
            and len({o.id for o in question.options}) == 4
            and len({name_key(o.text) for o in question.options}) == 4
            and len({o.comparison_key for o in question.options}) == 4
            and all(o.text.strip() for o in question.options),
            "invalid_options",
        )
        correct = [o for o in question.options if o.id == question.correct_option_id]
        require(len(correct) == 1, "invalid_correct_option")
        if question.type == QuestionType.MULTIPLE_CHOICE:
            expected, eligible = self.text(question)
        elif question.type == QuestionType.IMAGE_GUESS:
            expected, eligible = self.image(question)
        else:
            raise PackageValidationError("unsupported_mechanic", question.id)
        require(correct[0] == expected, "unsupported_correct_option")
        require(
            all(o == expected or o in eligible for o in question.options),
            "unsupported_distractor",
        )
        require(
            bool(question.evidence_ids)
            and all(key in self.rules.evidence for key in question.evidence_ids),
            "missing_evidence",
        )

    def text(
        self, question: QuestionCandidate
    ) -> tuple[CandidateOption, tuple[CandidateOption, ...]]:
        fact = question.fact
        template = self.text_templates.get(question.template_id)
        if (
            fact is None
            or fact not in self.snapshot.facts
            or not self.rules.fact_supported(fact)
            or question.image is not None
            or question.image_source_id is not None
            or template is None
        ):
            raise PackageValidationError("unsupported_fact", question.id)
        subject = self.rules.entities[fact.subject_id]
        title = entity_label(subject)
        path = self.paths.get(subject.id)
        if (
            path is None
            or template.property_id != fact.property_id
            or subject.entity_type not in template.subject_types
            or fact.value.kind != template.value_kind
            or self.rules.name_owners.get(name_key(title)) != {subject.id}
        ):
            raise PackageValidationError("invalid_template_context", question.id)
        groups = tuple(
            g
            for g in self.snapshot.groups
            if (g.subject_id, g.property_id) == (fact.subject_id, fact.property_id)
        )
        context, reason = answer_context(template, fact, groups, self.rules)
        if context is None:
            raise PackageValidationError(reason, question.id)
        context_ids: tuple[str, ...] = ()
        related_title = ""
        if template.incoming_context_property is not None:
            edges = [
                edge
                for edge in self.snapshot.relations
                if edge.target_id == subject.id
                and edge.fact.property_id == template.incoming_context_property
                and edge.fact in self.snapshot.facts
                and isinstance(edge.fact.value, EntityValue)
                and edge.fact.value.entity_id == edge.target_id
                and self.rules.fact_supported(edge.fact)
            ]
            owners = {edge.subject_id for edge in edges}
            if len(owners) != 1:
                raise PackageValidationError("invalid_incoming_context", question.id)
            owner_id = next(iter(owners))
            owner = self.rules.entities.get(owner_id)
            if (
                owner is None
                or owner_id not in self.paths
                or owner.entity_type != "film"
                or self.rules.name_owners.get(name_key(entity_label(owner)))
                != {owner_id}
                or not question.relation_path
                or question.relation_path[-1] not in edges
            ):
                raise PackageValidationError("invalid_incoming_context", question.id)
            path = (*self.paths[owner_id], question.relation_path[-1])
            context_ids = (owner_id,)
            related_title = quote(entity_label(owner))
        goal = SemanticGoal(
            fact.subject_id,
            fact.property_id,
            fact.qualifier_key,
            fact.comparison_key,
            fact.source_fact_ids,
            context_ids,
        )
        if (
            question.semantic_goal != goal
            or question.semantic_goal.evidence_ids
            or question.relation_path != path
            or question.difficulty != text_difficulty(template, fact, path)
        ):
            raise PackageValidationError("invalid_fact_context", question.id)
        evidence = fact.evidence_ids
        revision = None
        if isinstance(fact.value, EntityValue):
            entity = self.rules.entities[fact.value.entity_id]
            evidence = tuple(sorted(set(evidence) | set(entity.evidence_ids)))
            revision = entity.revision
        answer = render_value(fact.value, self.rules.entities)
        text, explanation = render_text_question(
            template, fact, title, answer, related_title, context, self.rules
        )
        if (
            question.text != text
            or question.explanation != explanation
            or answer_in_prompt(text, fact, answer, self.rules)
        ):
            raise PackageValidationError("unsupported_wording", question.id)
        expected = make_option(
            question.id,
            fact.value,
            fact.comparison_key,
            answer,
            OptionProvenance(
                "fact", evidence, fact.source_fact_ids, entity_revision=revision
            ),
        )
        result = self.rules.eligible_options(
            question.id, template, fact, context.true_facts
        )
        return expected, result.options if result.reason is None else ()

    def image(
        self, question: QuestionCandidate
    ) -> tuple[CandidateOption, tuple[CandidateOption, ...]]:
        image = question.image
        template = self.image_templates.get(question.template_id)
        if (
            image is None
            or image not in self.snapshot.images
            or question.fact is not None
            or template is None
        ):
            raise PackageValidationError("unsupported_image", question.id)
        source = image.source
        entity = self.rules.entities.get(source.entity_id)
        path = self.paths.get(source.entity_id)
        if (
            entity is None
            or path is None
            or question.image_source_id != source.id
            or entity.entity_type != template.entity_type
            or source.entity_revision != entity.revision
            or (path and path[-1].fact.property_id != template.link_property)
            or question.relation_path != path
            or entity.id in self.rules.ambiguous_ids
            or not source.author.strip()
            or not source.license.strip()
            or not source.resource.strip()
            or not re.fullmatch(r"[0-9a-fA-F]{64}", source.sha256)
            or not source.mime.startswith("image/")
            or source.width <= 0
            or source.height <= 0
            or source.qualifiers
            or image.qualifiers
            or not evidence_matches(
                self.rules.evidence,
                source.evidence_ids,
                source.entity_id,
                source.entity_revision,
                allowed_types=(SourceType.IMAGE,),
                origin=self.snapshot.origin,
            )
        ):
            raise PackageValidationError("invalid_image_context", question.id)
        if sum(item.source.id == source.id for item in self.snapshot.images) != 1:
            raise PackageValidationError("ambiguous_image", question.id)
        for item in self.snapshot.images:
            other = item.source
            if other.id == source.id:
                continue
            if (
                other.sha256.lower() == source.sha256.lower()
                and other.entity_id != source.entity_id
            ) or (
                other.sha256.lower() != source.sha256.lower()
                and (
                    other.resource == source.resource
                    or set(other.evidence_ids) & set(source.evidence_ids)
                )
            ):
                raise PackageValidationError("ambiguous_image", question.id)
        label = entity_label(entity)
        answer = EntityValue("entity", entity.id)
        evidence = tuple(sorted({*source.evidence_ids, *entity.evidence_ids}))
        goal = SemanticGoal(
            entity.id,
            "image_identity",
            (),
            value_key(answer),
            tuple(sorted({key for edge in path for key in edge.fact.source_fact_ids})),
            (self.snapshot.topic.root_entity_id,),
            evidence_ids=tuple(
                sorted(
                    {
                        *evidence,
                        *(key for edge in path for key in edge.fact.evidence_ids),
                    }
                )
            ),
        )
        explanation = (
            f"На иллюстрации представлен объект {quote(label)} "
            f"({template.answer_label}). "
            "Идентификация подтверждена материалом выбранной темы."
        )
        if (
            question.semantic_goal != goal
            or question.semantic_goal.evidence_ids != goal.evidence_ids
            or question.text != template.question
            or question.explanation != explanation
            or question.difficulty != min(3, int(template.difficulty) + len(path))
            or prompt_contains_name(question.text, self.rules.names[entity.id])
        ):
            raise PackageValidationError("unsupported_image_question", question.id)
        expected = make_option(
            question.id,
            answer,
            value_key(answer),
            label,
            OptionProvenance("image", evidence, entity_revision=entity.revision),
        )
        result = self.rules.comparable_entity_options(
            question.id,
            entity,
            (template.entity_type,),
            excluded_entity_ids={entity.id},
            excluded_names=set(self.rules.names[entity.id]),
        )
        return expected, result.options if result.reason is None else ()


def validate_package(package: QuizPackage, snapshot: NormalizedSnapshot) -> None:
    if package.topic_id != snapshot.topic.id or not origin_matches(
        snapshot.origin, snapshot.topic, snapshot.schema_version
    ):
        raise PackageValidationError("snapshot_mismatch")
    if (
        len(package.quizzes) != QUIZ_COUNT
        or {quiz.variant for quiz in package.quizzes} != set(range(1, QUIZ_COUNT + 1))
        or any(len(quiz.questions) != QUESTIONS_PER_QUIZ for quiz in package.quizzes)
    ):
        raise PackageValidationError("invalid_package_size")
    questions = tuple(q for quiz in package.quizzes for q in quiz.questions)
    if {q.type for q in questions} != set(QuestionType):
        raise PackageValidationError("missing_mechanic")
    if len(deduplicate_candidates(questions)) != PACKAGE_SIZE:
        raise PackageValidationError("duplicate_question")
    validator = _PackageValidator(snapshot)
    for question in questions:
        validator.check(question)
