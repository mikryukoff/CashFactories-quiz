"""Rule-based text candidate generation from normalized evidence."""

import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from random import Random

from backend.app.domain.enums import Difficulty, QuestionType
from backend.app.domain.models.generation_materials import (
    DateValue,
    EntityValue,
    MaterialValue,
    QuantityValue,
    TextValue,
)
from backend.app.domain.models.material_values import dates_overlap, name_key
from backend.app.domain.models.normalized_materials import (
    NormalizedFact,
    NormalizedGroup,
    NormalizedRelation,
    NormalizedSnapshot,
)
from backend.app.domain.models.question_candidate import (
    GenerationIssue,
    OptionProvenance,
    QuestionCandidate,
    SemanticGoal,
    TextGenerationReport,
    TextGenerationResult,
)
from backend.app.domain.question_distractors import (
    DistractorGenerator,
    entity_label,
    make_option,
    quote,
    render_date_context,
    render_value,
    stable_id,
)
from backend.app.domain.text_templates import TEXT_TEMPLATES, TextTemplate

_NUMBER_WORDS = {
    0: ("ноль", "нуля"),
    1: ("один", "одна", "одно", "одного", "одной", "одному"),
    2: ("два", "две", "двух", "двум"),
    3: ("три", "трёх", "трех", "трём", "трем"),
    4: ("четыре", "четырёх", "четырех"),
    5: ("пять", "пяти"),
    6: ("шесть", "шести"),
    7: ("семь", "семи"),
    8: ("восемь", "восьми"),
    9: ("девять", "девяти"),
    10: ("десять", "десяти"),
}


@dataclass(frozen=True, slots=True)
class _AnswerContext:
    true_facts: tuple[NormalizedFact, ...]
    qualifier: MaterialValue | None = None


def _fact_key(fact: NormalizedFact) -> tuple:
    return (
        fact.subject_id,
        fact.property_id,
        fact.subject_revision,
        fact.qualifier_key,
        fact.comparison_key,
        fact.source_fact_ids,
    )


def _paths(
    snapshot: NormalizedSnapshot, distractors: DistractorGenerator
) -> dict[str, tuple[NormalizedRelation, ...]]:
    adjacency: dict[str, list[NormalizedRelation]] = defaultdict(list)
    facts = set(snapshot.facts)
    reachable = set(snapshot.reachable_entity_ids)
    root = snapshot.topic.root_entity_id
    if root not in reachable or root not in distractors.entities:
        return {}
    if not distractors.entity_supported(distractors.entities[root]):
        return {}
    for edge in sorted(
        snapshot.relations, key=lambda item: (_fact_key(item.fact), item.target_id)
    ):
        fact = edge.fact
        target = distractors.entities.get(edge.target_id)
        if (
            fact in facts
            and isinstance(fact.value, EntityValue)
            and fact.value.entity_id == edge.target_id
            and edge.target_id in reachable
            and edge.subject_id in reachable
            and target is not None
            and distractors.entity_supported(target)
            and distractors.fact_supported(fact)
        ):
            adjacency[edge.subject_id].append(edge)
    result: dict[str, tuple[NormalizedRelation, ...]] = {root: ()}
    pending = deque([root])
    while pending:
        subject = pending.popleft()
        for edge in adjacency.get(subject, []):
            if edge.target_id not in result:
                result[edge.target_id] = (*result[subject], edge)
                pending.append(edge.target_id)
    return result


def _same_context(left: MaterialValue, right: MaterialValue) -> bool:
    if isinstance(left, DateValue) and isinstance(right, DateValue):
        return dates_overlap(left, right)
    if isinstance(left, TextValue) and isinstance(right, TextValue):
        return name_key(left.text) == name_key(right.text)
    return left == right


def _answer_context(
    template: TextTemplate,
    fact: NormalizedFact,
    groups: tuple[NormalizedGroup, ...],
    distractors: DistractorGenerator,
) -> tuple[_AnswerContext | None, str]:
    if not groups or any(
        group.status in ("conflicting", "ambiguous") for group in groups
    ):
        return None, "ambiguous_context"
    if any(
        group.status != "usable"
        or not group.complete
        or not group.facts
        or group.subject_revision != fact.subject_revision
        for group in groups
    ):
        return None, "incomplete_answer_set"
    all_facts = tuple(
        sorted((item for group in groups for item in group.facts), key=_fact_key)
    )
    if fact not in all_facts or any(
        not distractors.fact_supported(item) for item in all_facts
    ):
        return None, "missing_evidence"
    if len({group.cardinality for group in groups}) != 1:
        return None, "ambiguous_context"
    if any(item.value.kind != fact.value.kind for item in all_facts):
        return None, "ambiguous_context"
    for item in all_facts:
        if isinstance(item.value, EntityValue):
            entity = distractors.entities.get(item.value.entity_id)
            if entity is None or entity.entity_type not in template.target_types:
                return None, "incomplete_answer_set"
            if not distractors.entity_supported(entity):
                return None, "missing_evidence"
    if template.mode == "qualified":
        if (
            len(fact.qualifiers) != 1
            or fact.qualifiers[0].property_id != template.qualifier_id
        ):
            return None, "ambiguous_context"
        qualifier = fact.qualifiers[0].value
        expected = DateValue if template.qualifier_id == "start_date" else TextValue
        if not isinstance(qualifier, expected):
            return None, "ambiguous_context"
        # An unqualified assertion or another qualifier dimension could also
        # apply to the requested role/date, so uniqueness cannot be established.
        if any(
            len(group.qualifiers) != 1
            or group.qualifiers[0].property_id != template.qualifier_id
            or not isinstance(group.qualifiers[0].value, expected)
            for group in groups
        ):
            return None, "ambiguous_context"
        matching = tuple(
            item
            for group in groups
            if _same_context(group.qualifiers[0].value, qualifier)
            for item in group.facts
        )
        if {item.comparison_key for item in matching} != {fact.comparison_key}:
            return None, "ambiguous_context"
        return _AnswerContext(matching, qualifier), ""
    if any(group.qualifiers for group in groups):
        return None, "ambiguous_context"
    if template.mode == "single" and (
        groups[0].cardinality != "single" or len(all_facts) != 1
    ):
        return None, "ambiguous_context"
    return _AnswerContext(all_facts), ""


def _words(value: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\w+", name_key(value)))


def _city_name_forms(label: str) -> set[str]:
    """Conservative prompt-leak detection; never an identity or display rule."""
    word = name_key(label)
    if len(word) < 5 or not re.fullmatch(r"[а-яё]+", word):
        return set()
    if word.endswith(("ь", "й")):
        return {word[:-1] + ending for ending in ("я", "ю", "ем", "ём", "е", "и")}
    if word.endswith(("а", "я")):
        return {word[:-1] + ending for ending in ("ы", "и", "е", "у", "ю", "ой", "ей")}
    if word[-1] in "бвгджзклмнпрстфхцчшщ":
        return {word + ending for ending in ("а", "у", "ом", "е", "ы")}
    return set()


def _answer_in_prompt(
    prompt: str, fact: NormalizedFact, answer: str, distractors: DistractorGenerator
) -> bool:
    text = " " + " ".join(_words(prompt)) + " "
    labels = {answer}
    if isinstance(fact.value, EntityValue):
        labels.update(distractors.names.get(fact.value.entity_id, set()))
        entity = distractors.entities.get(fact.value.entity_id)
        if entity is not None and entity.entity_type == "city":
            labels.update(_city_name_forms(entity.label))
    elif isinstance(fact.value, QuantityValue) and fact.value.unit == "1":
        amount = fact.value.amount
        if amount in _NUMBER_WORDS:
            labels.update(_NUMBER_WORDS[int(amount)])
    return any(
        bool(words := _words(label)) and " " + " ".join(words) + " " in text
        for label in labels
    )


def _difficulty(
    template: TextTemplate, fact: NormalizedFact, path: tuple[NormalizedRelation, ...]
) -> Difficulty:
    level = int(template.difficulty) + min(len(path), 2)
    if isinstance(fact.value, DateValue) and fact.value.precision != "year":
        level += 1
    if fact.qualifiers:
        level += 2
    return Difficulty(min(level, 3))


class _TextGenerator:
    def __init__(self, snapshot: NormalizedSnapshot, seed: int) -> None:
        self.snapshot = snapshot
        self.seed = seed
        self.distractors = DistractorGenerator(snapshot)
        self.usable_facts = set(snapshot.facts)
        self.paths = _paths(snapshot, self.distractors)
        self.groups: dict[tuple[str, str], list[NormalizedGroup]] = defaultdict(list)
        for group in snapshot.groups:
            self.groups[group.subject_id, group.property_id].append(group)
        self.issues: list[GenerationIssue] = []

    def incoming_context(
        self, template: TextTemplate, fact: NormalizedFact
    ) -> tuple[NormalizedRelation | None, str]:
        owners: dict[str, NormalizedRelation] = {}
        for edge in sorted(
            self.snapshot.relations, key=lambda item: _fact_key(item.fact)
        ):
            if (
                edge.target_id == fact.subject_id
                and edge.fact.property_id == template.incoming_context_property
                and edge.fact in self.usable_facts
                and isinstance(edge.fact.value, EntityValue)
                and edge.fact.value.entity_id == edge.target_id
                and self.distractors.fact_supported(edge.fact)
            ):
                owners.setdefault(edge.subject_id, edge)
        if len(owners) != 1:
            return None, "ambiguous_context" if owners else "missing_relation_path"
        edge = next(iter(owners.values()))
        entity = self.distractors.entities.get(edge.subject_id)
        if (
            entity is None
            or entity.id not in self.paths
            or entity.entity_type != "film"
        ):
            return None, "missing_relation_path"
        if not self.distractors.entity_supported(entity):
            return None, "missing_evidence"
        if self.distractors.name_owners.get(name_key(entity_label(entity)), set()) != {
            entity.id
        }:
            return None, "ambiguous_subject_name"
        return edge, ""

    def reject(
        self, code: str, fact: NormalizedFact, template_id: str = "", detail: str = ""
    ) -> None:
        self.issues.append(
            GenerationIssue(
                code,
                fact.subject_id,
                fact.property_id,
                fact.source_fact_ids,
                template_id,
                detail,
            )
        )

    def candidate(
        self, template: TextTemplate, fact: NormalizedFact
    ) -> QuestionCandidate | None:
        if not self.distractors.fact_supported(fact):
            self.reject("missing_evidence", fact, template.id)
            return None
        path = self.paths.get(fact.subject_id)
        if path is None:
            self.reject("missing_relation_path", fact, template.id)
            return None
        subject = self.distractors.entities[fact.subject_id]
        title = entity_label(subject)
        if self.distractors.name_owners.get(name_key(title), set()) != {subject.id}:
            self.reject("ambiguous_subject_name", fact, template.id)
            return None
        groups = tuple(self.groups[fact.subject_id, fact.property_id])
        context, reason = _answer_context(template, fact, groups, self.distractors)
        if context is None:
            self.reject(reason, fact, template.id)
            return None
        related_title = ""
        context_entity_ids: tuple[str, ...] = ()
        if template.incoming_context_property is not None:
            edge, reason = self.incoming_context(template, fact)
            if edge is None:
                self.reject(reason, fact, template.id)
                return None
            related_title = quote(
                entity_label(self.distractors.entities[edge.subject_id])
            )
            context_entity_ids = (edge.subject_id,)
            path = (*self.paths[edge.subject_id], edge)
        value = fact.value
        evidence_ids = fact.evidence_ids
        entity_revision = None
        if isinstance(value, EntityValue):
            entity = self.distractors.entities.get(value.entity_id)
            if entity is None or entity.entity_type not in template.target_types:
                self.reject("invalid_answer_type", fact, template.id)
                return None
            if not self.distractors.entity_supported(entity):
                self.reject("missing_evidence", fact, template.id, detail=entity.id)
                return None
            if entity.id in self.distractors.ambiguous_ids:
                self.reject(
                    "conflicting_option_names", fact, template.id, detail=entity.id
                )
                return None
            evidence_ids = tuple(sorted(set(evidence_ids) | set(entity.evidence_ids)))
            entity_revision = entity.revision
        answer = render_value(value, self.distractors.entities)
        qualifier_display = ""
        if isinstance(context.qualifier, DateValue):
            qualifier_display = render_date_context(context.qualifier)
        elif isinstance(context.qualifier, TextValue):
            qualifier_display = quote(context.qualifier.text)
        prompt = template.question
        if isinstance(value, DateValue) and prompt.startswith("Когда "):
            precision_prompt = {
                "year": "В каком году",
                "month": "В каком месяце и году",
                "day": "Когда",
            }[value.precision]
            prompt = prompt.replace("Когда", precision_prompt, 1)
        question = prompt.format(
            subject=quote(title), context=qualifier_display, related=related_title
        )
        if _answer_in_prompt(question, fact, answer, self.distractors):
            self.reject("answer_in_prompt", fact, template.id)
            return None
        goal = SemanticGoal(
            fact.subject_id,
            fact.property_id,
            fact.qualifier_key,
            fact.comparison_key,
            fact.source_fact_ids,
            context_entity_ids,
        )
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
            fact.subject_id,
            fact.subject_revision,
            fact.property_id,
            fact.qualifier_key,
            fact.comparison_key,
            context_entity_ids,
        )
        correct = make_option(
            candidate_id,
            value,
            fact.comparison_key,
            answer,
            OptionProvenance(
                "fact",
                evidence_ids,
                fact.source_fact_ids,
                entity_revision=entity_revision,
            ),
        )
        rng = Random(f"{self.seed}:{candidate_id}")
        alternatives = self.distractors.generate(
            candidate_id, template, fact, context.true_facts, correct, rng
        )
        if alternatives.reason is not None:
            self.reject(alternatives.reason, fact, template.id, alternatives.detail)
            return None
        options = [correct, *alternatives.options]
        rng.shuffle(options)
        suffix = ""
        if context.qualifier is not None:
            rendered = render_value(context.qualifier, self.distractors.entities)
            suffix = f" ({template.qualifier_label} — {rendered})"
        if related_title:
            suffix = f" (фильм {related_title})"
        explanation = (
            f"{quote(title)}. {template.answer_label.capitalize()}{suffix} — {answer}."
        )
        return QuestionCandidate(
            candidate_id,
            self.snapshot.topic.id,
            template.id,
            QuestionType.MULTIPLE_CHOICE,
            question,
            tuple(options),
            correct.id,
            explanation,
            _difficulty(template, fact, path),
            path,
            goal,
            origin,
            self.snapshot.schema_version,
            fact=fact,
        )

    def run(self) -> TextGenerationResult:
        candidates = []
        applications = 0
        applicable = set()
        facts = sorted(self.snapshot.facts, key=_fact_key)
        for fact in facts:
            templates = [
                template
                for template in TEXT_TEMPLATES
                if template.property_id == fact.property_id
            ]
            if not templates:
                self.reject("unsupported_property", fact)
                continue
            subject = self.distractors.entities.get(fact.subject_id)
            matching = [
                template
                for template in templates
                if subject is not None
                and subject.entity_type in template.subject_types
                and fact.value.kind == template.value_kind
            ]
            if not matching:
                self.reject("template_not_applicable", fact)
                continue
            for template in sorted(matching, key=lambda item: item.id):
                applications += 1
                applicable.add(template.id)
                if candidate := self.candidate(template, fact):
                    candidates.append(candidate)
        root = sum(
            candidate.subject_id == self.snapshot.topic.root_entity_id
            for candidate in candidates
        )
        property_counts = Counter(c.semantic_goal.property_id for c in candidates)
        kind_counts = Counter(c.correct_value.kind for c in candidates)
        difficulty_counts = Counter(int(c.difficulty) for c in candidates)
        report = TextGenerationReport(
            considered_facts=len(facts),
            applicable_templates=len(applicable),
            template_applications=applications,
            generated_candidates=len(candidates),
            rejected_candidates=len(self.issues),
            skipped_groups=tuple(
                sorted(
                    Counter(
                        group.status
                        for group in self.snapshot.groups
                        if group.status != "usable"
                    ).items()
                )
            ),
            by_property=tuple(
                (key, property_counts[key])
                for key in sorted({fact.property_id for fact in facts})
            ),
            by_value_kind=tuple(
                (key, kind_counts[key])
                for key in ("date", "entity", "quantity", "text")
            ),
            by_difficulty=tuple(
                (level, difficulty_counts[level]) for level in (1, 2, 3)
            ),
            root_questions=root,
            related_questions=len(candidates) - root,
            issues=tuple(sorted(self.issues)),
        )
        return TextGenerationResult(tuple(candidates), report)


def generate_text_candidates(
    snapshot: NormalizedSnapshot, *, seed: int = 42
) -> TextGenerationResult:
    """Return text candidates and diagnostic reasons without performing I/O."""
    return _TextGenerator(snapshot, seed).run()
