"""Run rule-based text generation against local material fixtures."""

import argparse
import asyncio
import json
import sys
from collections import Counter
from dataclasses import asdict
from decimal import Decimal

from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import MaterialsProvider
from backend.app.domain.models.question_candidate import QuestionCandidate
from backend.app.domain.text_generation import generate_text_candidates
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from tools.check_materials import normalization_summary


def candidate_payload(candidate: QuestionCandidate) -> dict[str, object]:
    fact = candidate.fact
    if fact is None:
        raise ValueError("Expected a text candidate backed by a fact")
    return {
        "id": candidate.id,
        "topic_id": candidate.topic_id,
        "template_id": candidate.template_id,
        "type": candidate.type,
        "text": candidate.text,
        "options": [asdict(option) for option in candidate.options],
        "correct_option_id": candidate.correct_option_id,
        "correct_value": asdict(candidate.correct_value),
        "correct_answer": next(
            option.text
            for option in candidate.options
            if option.id == candidate.correct_option_id
        ),
        "explanation": candidate.explanation,
        "difficulty": candidate.difficulty,
        "subject_id": candidate.subject_id,
        "property_id": fact.property_id,
        "source_property_ids": fact.source_property_ids,
        "subject_revision": fact.subject_revision,
        "qualifiers": [asdict(qualifier) for qualifier in fact.qualifiers],
        "source_fact_ids": candidate.source_fact_ids,
        "answer_evidence_ids": fact.evidence_ids,
        "evidence_ids": candidate.evidence_ids,
        "relation_path": [
            {
                "subject_id": edge.subject_id,
                "property_id": edge.fact.property_id,
                "target_id": edge.target_id,
                "source_fact_ids": edge.fact.source_fact_ids,
                "evidence_ids": edge.fact.evidence_ids,
            }
            for edge in candidate.relation_path
        ],
        "semantic_goal": asdict(candidate.semantic_goal),
        "origin": asdict(candidate.origin),
        "schema_version": candidate.schema_version,
    }


def encode_value(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Unsupported serialization type: {type(value).__name__}")


async def diagnose(
    provider: MaterialsProvider, *, seed: int, topic_id: str | None = None
) -> None:
    ids = (
        (topic_id,)
        if topic_id is not None
        else tuple(topic.id for topic in await provider.list_topics())
    )
    for key in ids:
        bundle = await provider.load(key)
        normalized = normalize_materials(bundle)
        result = generate_text_candidates(normalized.snapshot, seed=seed)
        report = asdict(result.report)
        report["reason_counts"] = dict(
            sorted(Counter(issue.code for issue in result.report.issues).items())
        )
        payload = {
            "topic_id": bundle.topic.id,
            "title": bundle.topic.title,
            "seed": seed,
            "origin": asdict(bundle.origin),
            "normalization": normalization_summary(normalized),
            "generation": report,
            "candidates": [
                candidate_payload(candidate) for candidate in result.candidates
            ],
        }
        sys.stdout.write(
            json.dumps(payload, ensure_ascii=False, default=encode_value) + "\n"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--synthetic", action="store_true", required=True)
    parser.add_argument("--negative", action="store_true")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--topic", help="Synthetic topic ID or slug")
    args = parser.parse_args()
    provider: MaterialsProvider = FixtureProvider(
        collection="negative" if args.negative else "topics"
    )
    topic_id = args.topic
    if topic_id is not None and not topic_id.startswith("synthetic:"):
        topic_id = f"synthetic:{topic_id}"
    asyncio.run(diagnose(provider, seed=args.seed, topic_id=topic_id))


if __name__ == "__main__":
    main()
