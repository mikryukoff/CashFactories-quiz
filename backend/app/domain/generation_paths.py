"""Deterministic confirmed paths from a generation topic to its entities."""

from collections import defaultdict, deque

from backend.app.domain.models.generation_materials import EntityValue
from backend.app.domain.models.normalized_materials import (
    NormalizedFact,
    NormalizedRelation,
    NormalizedSnapshot,
)
from backend.app.domain.question_distractors import DistractorGenerator


def fact_sort_key(fact: NormalizedFact) -> tuple:
    return (
        fact.subject_id,
        fact.property_id,
        fact.subject_revision,
        fact.qualifier_key,
        fact.comparison_key,
        fact.source_fact_ids,
    )


def confirmed_paths(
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
        snapshot.relations, key=lambda item: (fact_sort_key(item.fact), item.target_id)
    ):
        fact = edge.fact
        target = distractors.entities.get(edge.target_id)
        if (
            fact in facts
            and isinstance(fact.value, EntityValue)
            and (
                fact.value.entity_id == edge.target_id
                or (
                    fact.property_id in {"father", "mother"}
                    and fact.subject_id == edge.target_id
                    and fact.value.entity_id == edge.subject_id
                )
            )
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
