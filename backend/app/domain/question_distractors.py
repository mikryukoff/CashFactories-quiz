"""Typed, reproducible alternatives drawn from a normalized snapshot."""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from random import Random

from backend.app.domain.enums import SourceType
from backend.app.domain.material_provenance import evidence_belongs, record_belongs
from backend.app.domain.models.generation_materials import (
    DateValue,
    EntityValue,
    MaterialEntity,
    MaterialEvidence,
    MaterialOrigin,
    MaterialValue,
    QuantityValue,
    TextValue,
)
from backend.app.domain.models.material_values import (
    ValueKey,
    canonical_amount,
    date_bounds,
    dates_overlap,
    name_key,
    value_key,
)
from backend.app.domain.models.normalized_materials import (
    NormalizedFact,
    NormalizedSnapshot,
)
from backend.app.domain.models.question_candidate import (
    CandidateOption,
    OptionProvenance,
)
from backend.app.domain.text_templates import TextTemplate

_MONTHS = (
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
)
_MONTHS_IN = (
    "январе",
    "феврале",
    "марте",
    "апреле",
    "мае",
    "июне",
    "июле",
    "августе",
    "сентябре",
    "октябре",
    "ноябре",
    "декабре",
)
_UNITS = {
    "1": "",
    "cm": "см",
    "mm": "мм",
    "m": "м",
    "g": "г",
    "kg": "кг",
    "min": "мин",
    "fictional-credit": "кредитов",
}


def stable_id(prefix: str, *parts: object) -> str:
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return prefix + "-" + hashlib.sha256(raw).hexdigest()


def entity_label(entity: MaterialEntity) -> str:
    # A title wrapper is a catalogue label, while the verified alias is the
    # title itself. This applies to any film with that same representation.
    if entity.entity_type == "film":
        for prefix in ("Кинофильм «", "Фильм «"):
            if entity.label.startswith(prefix) and entity.label.endswith("»"):
                title = entity.label[len(prefix) : -1]
                if title in entity.aliases:
                    return title
    return entity.label


def quote(text: str) -> str:
    return "«" + text.replace("«", "„").replace("»", "“") + "»"


def prompt_contains_name(prompt: str, labels: Iterable[str]) -> bool:
    text = " " + " ".join(re.findall(r"\w+", name_key(prompt))) + " "
    return any(
        bool(words := re.findall(r"\w+", name_key(label)))
        and " " + " ".join(words) + " " in text
        for label in labels
    )


def quantity_label(value: QuantityValue, places: int | None = None) -> str:
    amount = canonical_amount(value.amount)
    exponent = amount.as_tuple().exponent
    assert isinstance(exponent, int)
    if exponent < -6 or amount.adjusted() > 12:
        number = str(amount)
    elif places is None:
        number = format(amount, "f")
    else:
        number = format(amount, f".{places}f")
    number = number.replace(".", ",")
    unit = _UNITS.get(value.unit, value.unit)
    return f"{number} {unit}" if unit else number


def render_value(value: MaterialValue, entities: Mapping[str, MaterialEntity]) -> str:
    if isinstance(value, EntityValue):
        return entity_label(entities[value.entity_id])
    if isinstance(value, DateValue):
        if value.precision == "year":
            return value.value
        start, _ = date_bounds(value)
        if value.precision == "month":
            return f"{_MONTHS[start.month - 1]} {start.year:04d}"
        return f"{start.day:02d}.{start.month:02d}.{start.year:04d}"
    if isinstance(value, QuantityValue):
        return quantity_label(value)
    return value.text


def render_date_context(value: DateValue) -> str:
    start, _ = date_bounds(value)
    if value.precision == "year":
        return f"в {start.year:04d} году"
    if value.precision == "month":
        return f"в {_MONTHS_IN[start.month - 1]} {start.year:04d} года"
    return render_value(value, {})


def evidence_matches(
    evidence: Mapping[str, MaterialEvidence],
    ids: tuple[str, ...],
    subject_id: str,
    revision: str,
    *,
    allowed_types: tuple[SourceType, ...] = (SourceType.ARTICLE, SourceType.FACT),
    origin: MaterialOrigin | None = None,
) -> bool:
    return bool(ids) and all(
        (item := evidence.get(key)) is not None
        and item.subject_id == subject_id
        and item.revision == revision
        and item.source_type in allowed_types
        and any(char.isalnum() for char in item.excerpt)
        and (origin is None or evidence_belongs(origin, item))
        for key in ids
    )


def make_option(
    candidate_id: str,
    value: MaterialValue,
    comparison_key: ValueKey,
    text: str,
    provenance: OptionProvenance,
) -> CandidateOption:
    return CandidateOption(
        stable_id("option", candidate_id, comparison_key),
        text,
        value,
        comparison_key,
        provenance,
    )


@dataclass(frozen=True, slots=True)
class DistractorResult:
    options: tuple[CandidateOption, ...] = ()
    reason: str | None = None
    detail: str = ""


class DistractorGenerator:
    def __init__(self, snapshot: NormalizedSnapshot) -> None:
        self.snapshot = snapshot
        self.entities = {entity.id: entity for entity in snapshot.entities}
        self.evidence = {item.id: item for item in snapshot.evidence}
        self.names: dict[str, set[str]] = {
            entity.id: {name_key(entity.label), *(name_key(a) for a in entity.aliases)}
            for entity in snapshot.entities
        }
        for entry in snapshot.names:
            for key in entry.entity_ids:
                if key in self.names:
                    self.names[key].add(entry.key)
        self.ambiguous_ids = {
            key for entry in snapshot.alias_collisions for key in entry.entity_ids
        }
        self.name_owners: dict[str, set[str]] = {}
        for entity_id, names in self.names.items():
            for name in names:
                if name:
                    self.name_owners.setdefault(name, set()).add(entity_id)
        self.ambiguous_ids.update(
            entity_id
            for owners in self.name_owners.values()
            if len(owners) > 1
            for entity_id in owners
        )
        self.facts = snapshot.facts

    def fact_supported(self, fact: NormalizedFact) -> bool:
        subject = self.entities.get(fact.subject_id)
        return (
            subject is not None
            and subject.revision == fact.subject_revision
            and bool(fact.source_fact_ids)
            and all(
                record_belongs(self.snapshot.origin, key)
                for key in fact.source_fact_ids
            )
            and evidence_matches(
                self.evidence,
                fact.evidence_ids,
                fact.subject_id,
                fact.subject_revision,
                origin=self.snapshot.origin,
            )
        )

    def entity_supported(self, entity: MaterialEntity) -> bool:
        return record_belongs(self.snapshot.origin, entity.id) and evidence_matches(
            self.evidence,
            entity.evidence_ids,
            entity.id,
            entity.revision,
            origin=self.snapshot.origin,
        )

    def entity_options(
        self,
        candidate_id: str,
        template: TextTemplate,
        fact: NormalizedFact,
        true_facts: tuple[NormalizedFact, ...],
    ) -> DistractorResult:
        assert isinstance(fact.value, EntityValue)
        correct = self.entities.get(fact.value.entity_id)
        if correct is None:
            return DistractorResult(reason="invalid_answer_type")
        true_ids = {
            item.value.entity_id
            for item in true_facts
            if isinstance(item.value, EntityValue)
        }
        true_ids.add(correct.id)
        true_names = {name for key in true_ids for name in self.names.get(key, set())}
        return self.comparable_entity_options(
            candidate_id,
            correct,
            template.target_types,
            excluded_entity_ids=true_ids | {fact.subject_id},
            excluded_names=true_names,
            relation_subject_id=fact.subject_id,
        )

    def comparable_entity_options(
        self,
        candidate_id: str,
        correct: MaterialEntity,
        allowed_types: tuple[str, ...],
        *,
        excluded_entity_ids: set[str],
        excluded_names: set[str],
        relation_subject_id: str | None = None,
    ) -> DistractorResult:
        """Candidates from a curated pool containing the supported correct entity."""
        if (
            self.entities.get(correct.id) != correct
            or correct.entity_type not in allowed_types
        ):
            return DistractorResult(reason="invalid_answer_type")
        if not self.entity_supported(correct):
            return DistractorResult(reason="missing_evidence", detail=correct.id)
        if correct.id in self.ambiguous_ids:
            return DistractorResult(
                reason="conflicting_option_names", detail=correct.id
            )
        if correct.id == relation_subject_id:
            return DistractorResult(reason="ambiguous_context", detail="self_relation")
        excluded = excluded_entity_ids | self.ambiguous_ids | {correct.id}
        blocked_names = {name_key(name) for name in excluded_names} | self.names[
            correct.id
        ]
        eligible_pools: dict[str, set[str]] = {}
        for pool in self.snapshot.pools:
            if (
                pool.entity_type != correct.entity_type
                or correct.id not in pool.entity_ids
                or not record_belongs(self.snapshot.origin, pool.id)
            ):
                continue
            for key in pool.entity_ids:
                eligible_pools.setdefault(key, set()).add(pool.id)
        options = []
        for key, pools in sorted(eligible_pools.items()):
            entity = self.entities.get(key)
            if (
                entity is None
                or entity.entity_type != correct.entity_type
                or key in excluded
                or self.names[key] & blocked_names
                or not self.entity_supported(entity)
            ):
                continue
            value = EntityValue("entity", key)
            options.append(
                make_option(
                    candidate_id,
                    value,
                    value_key(value),
                    entity_label(entity),
                    OptionProvenance(
                        "entity_pool",
                        entity.evidence_ids,
                        pool_ids=tuple(sorted(pools)),
                        entity_revision=entity.revision,
                    ),
                )
            )
        return DistractorResult(
            tuple(options), detail=f"comparable_pool_members={len(options)}"
        )

    def date_options(
        self,
        candidate_id: str,
        correct: DateValue,
        true_facts: tuple[NormalizedFact, ...],
    ) -> DistractorResult:
        start, _ = date_bounds(correct)
        dates = []
        if correct.precision == "year":
            for shift in (-10, -8, -5, -3, -2, -1, 1, 2, 3, 5, 8, 10):
                year = start.year + shift
                if 1 <= year <= 9999:
                    dates.append(
                        (DateValue("date", f"{year:04d}", "year"), shift, "years")
                    )
        elif correct.precision == "month":
            month_index = (start.year - 1) * 12 + start.month - 1
            for shift in (-12, -6, -3, -2, -1, 1, 2, 3, 6, 12):
                index = month_index + shift
                if 0 <= index < 9999 * 12:
                    year, month = divmod(index, 12)
                    dates.append(
                        (
                            DateValue(
                                "date", f"{year + 1:04d}-{month + 1:02d}", "month"
                            ),
                            shift,
                            "months",
                        )
                    )
        else:
            for shift in (-365, -90, -30, -14, -7, -1, 1, 7, 14, 30, 90, 365):
                ordinal = start.toordinal() + shift
                if 1 <= ordinal <= date.max.toordinal():
                    dates.append(
                        (
                            DateValue(
                                "date", date.fromordinal(ordinal).isoformat(), "day"
                            ),
                            shift,
                            "days",
                        )
                    )
        true_dates = [
            correct,
            *(f.value for f in true_facts if isinstance(f.value, DateValue)),
        ]
        options = tuple(
            make_option(
                candidate_id,
                value,
                value_key(value),
                render_value(value, self.entities),
                OptionProvenance("date_offset", detail=f"{shift:+d} {unit}"),
            )
            for value, shift, unit in dates
            if not any(dates_overlap(value, actual) for actual in true_dates)
        )
        if len(options) < 3:
            return DistractorResult(
                reason="invalid_date_alternative", detail=str(len(options))
            )
        return DistractorResult(options)

    def scene_limit(self, fact: NormalizedFact) -> Decimal | None:
        films = {
            edge.subject_id
            for edge in self.snapshot.relations
            if edge.target_id == fact.subject_id
            and edge.fact.property_id == "film_prop"
            and edge.fact in self.facts
            and self.fact_supported(edge.fact)
        }
        counts = [
            item.value.amount
            for item in self.facts
            if item.subject_id in films
            and item.property_id == "scene_count"
            and isinstance(item.value, QuantityValue)
            and item.value.unit == "1"
            and self.fact_supported(item)
        ]
        return min(counts) if counts else None

    def quantity_options(
        self,
        candidate_id: str,
        template: TextTemplate,
        fact: NormalizedFact,
        true_facts: tuple[NormalizedFact, ...],
    ) -> DistractorResult:
        assert isinstance(fact.value, QuantityValue)
        correct = fact.value
        policy = next(
            (p for p in template.quantity_policies if p.unit == correct.unit), None
        )
        amount = canonical_amount(correct.amount)
        exponent = amount.as_tuple().exponent
        assert isinstance(exponent, int)
        if policy is None:
            return DistractorResult(
                reason="invalid_quantity_range", detail="unsupported_unit"
            )
        maximum = policy.maximum
        if (
            fact.property_id == "first_scene"
            and (limit := self.scene_limit(fact)) is not None
        ):
            maximum = min(maximum, limit)
        if (
            not policy.minimum <= amount <= maximum
            or exponent < -6
            or (policy.integral and exponent < 0)
        ):
            return DistractorResult(
                reason="invalid_quantity_range", detail="correct_value"
            )
        actual = [f.value for f in true_facts if isinstance(f.value, QuantityValue)]
        if any(value.unit != correct.unit for value in actual):
            return DistractorResult(
                reason="invalid_quantity_range", detail="incompatible_units"
            )
        true_keys = {value_key(value) for value in (*actual, correct)}
        options = []
        with localcontext() as context:
            context.prec = 40
            quantum = Decimal(1).scaleb(min(exponent, 0))
            step = max(
                quantum,
                (abs(amount) / Decimal(10)).quantize(quantum, rounding=ROUND_HALF_UP),
            )
            for shift in (-5, -4, -3, -2, -1, 1, 2, 3, 4, 5):
                alternative = canonical_amount(amount + step * shift)
                if not policy.minimum <= alternative <= maximum:
                    continue
                value = QuantityValue("quantity", alternative, correct.unit)
                key = value_key(value)
                if key in true_keys:
                    continue
                options.append(
                    make_option(
                        candidate_id,
                        value,
                        key,
                        quantity_label(value, places=max(0, -exponent)),
                        OptionProvenance(
                            "quantity_offset",
                            detail=f"delta={alternative - amount} {correct.unit}",
                        ),
                    )
                )
        return DistractorResult(
            tuple(options), detail=f"quantity_alternatives={len(options)}"
        )

    def text_options(
        self,
        candidate_id: str,
        fact: NormalizedFact,
        true_facts: tuple[NormalizedFact, ...],
    ) -> DistractorResult:
        subject = self.entities[fact.subject_id]
        true_keys = {actual.comparison_key for actual in (*true_facts, fact)}
        true_names = {
            name_key(actual.value.text)
            for actual in (*true_facts, fact)
            if isinstance(actual.value, TextValue)
        }
        options: dict[ValueKey, CandidateOption] = {}
        for item in sorted(
            self.facts, key=lambda f: (f.subject_id, f.property_id, f.comparison_key)
        ):
            comparable = self.entities.get(item.subject_id)
            if (
                comparable is None
                or comparable.entity_type != subject.entity_type
                or item.property_id != fact.property_id
                or item.qualifier_key != fact.qualifier_key
                or not isinstance(item.value, TextValue)
                or item.comparison_key in true_keys
                or name_key(item.value.text) in true_names
                or not self.fact_supported(item)
            ):
                continue
            options.setdefault(
                item.comparison_key,
                make_option(
                    candidate_id,
                    item.value,
                    item.comparison_key,
                    item.value.text,
                    OptionProvenance(
                        "text_fact", item.evidence_ids, item.source_fact_ids
                    ),
                ),
            )
        return DistractorResult(
            tuple(options.values()), detail=f"comparable_text_values={len(options)}"
        )

    def eligible_options(
        self,
        candidate_id: str,
        template: TextTemplate,
        fact: NormalizedFact,
        true_facts: tuple[NormalizedFact, ...],
    ) -> DistractorResult:
        value = fact.value
        if isinstance(value, EntityValue):
            return self.entity_options(candidate_id, template, fact, true_facts)
        if isinstance(value, DateValue):
            return self.date_options(candidate_id, value, true_facts)
        if isinstance(value, QuantityValue):
            return self.quantity_options(candidate_id, template, fact, true_facts)
        return self.text_options(candidate_id, fact, true_facts)

    def generate(
        self,
        candidate_id: str,
        template: TextTemplate,
        fact: NormalizedFact,
        true_facts: tuple[NormalizedFact, ...],
        correct: CandidateOption,
        rng: Random,
    ) -> DistractorResult:
        result = self.eligible_options(candidate_id, template, fact, true_facts)
        return select_three_distractors(result, correct, rng)


def select_three_distractors(
    result: DistractorResult, correct: CandidateOption, rng: Random
) -> DistractorResult:
    """Select three distinct alternatives with an unchanged local RNG order."""
    if result.reason is not None:
        return result
    candidates = sorted(result.options, key=lambda o: (o.comparison_key, o.id))
    rng.shuffle(candidates)
    used_keys = {correct.comparison_key}
    used_names = {name_key(correct.text)}
    selected = []
    for option in candidates:
        key = name_key(option.text)
        if option.comparison_key in used_keys or key in used_names:
            continue
        used_keys.add(option.comparison_key)
        used_names.add(key)
        selected.append(option)
        if len(selected) == 3:
            return DistractorResult(tuple(selected))
    return DistractorResult(
        reason="insufficient_distractors",
        detail=f"{result.detail};distinct_alternatives={len(selected)}",
    )
