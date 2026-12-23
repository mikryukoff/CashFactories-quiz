"""Identify repeated knowledge targets independently of wording and source IDs."""

import re
from collections.abc import Iterable

from backend.app.domain.models.material_values import QualifierKey, ValueKey, name_key
from backend.app.domain.models.question_candidate import QuestionCandidate

type KnowledgeKey = tuple[str, str, str, QualifierKey, ValueKey]
type PromptKey = tuple[str, str, str]


def knowledge_key(candidate: QuestionCandidate) -> KnowledgeKey:
    goal = candidate.semantic_goal
    return (
        candidate.topic_id,
        goal.subject_id,
        goal.property_id,
        goal.qualifier_key,
        goal.answer_key,
    )


def question_text_key(text: str) -> str:
    return " ".join(re.findall(r"\w+", name_key(text)))


def prompt_key(candidate: QuestionCandidate) -> PromptKey:
    # Identical visual prompts are legitimate when the images differ.
    if candidate.image is not None:
        return candidate.topic_id, "image", candidate.image.source.sha256.lower()
    return (
        candidate.topic_id,
        "text",
        question_text_key(candidate.text),
    )


def deduplicate_candidates(
    candidates: Iterable[QuestionCandidate],
) -> tuple[QuestionCandidate, ...]:
    """Keep one deterministic representative per knowledge target or prompt."""
    targets: set[KnowledgeKey] = set()
    prompts: set[PromptKey] = set()
    ids: set[str] = set()
    unique = []
    for candidate in sorted(
        candidates, key=lambda item: (item.id, tuple(o.id for o in item.options))
    ):
        target, prompt = knowledge_key(candidate), prompt_key(candidate)
        if target in targets or prompt in prompts or candidate.id in ids:
            continue
        targets.add(target)
        prompts.add(prompt)
        ids.add(candidate.id)
        unique.append(candidate)
    return tuple(unique)
