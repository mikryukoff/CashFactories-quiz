"""Run rule-based generation against local material fixtures."""

import argparse
import asyncio
import json
import sys
from collections import Counter
from dataclasses import asdict
from decimal import Decimal
from typing import Literal

from backend.app.application.services.material_provider import WikimediaProvider
from backend.app.domain.image_generation import generate_image_candidates
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import MaterialsProvider
from backend.app.domain.models.question_candidate import (
    ImageGenerationReport,
    QuestionCandidate,
    TextGenerationReport,
)
from backend.app.domain.quiz_generation import InsufficientMaterials, compose_package
from backend.app.domain.quiz_validation import validate_package
from backend.app.domain.text_generation import generate_text_candidates
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from tools.check_materials import normalization_summary


def candidate_payload(candidate: QuestionCandidate) -> dict[str, object]:
    fact = candidate.fact
    image = candidate.image
    if fact is None and image is None:
        raise ValueError("Expected a candidate backed by a fact or image")
    source = image.source if image is not None else None
    goal = asdict(candidate.semantic_goal)
    # Retain the exact pre-image text diagnostic contract.
    if not candidate.semantic_goal.evidence_ids:
        goal.pop("evidence_ids")
    correct = next(
        option
        for option in candidate.options
        if option.id == candidate.correct_option_id
    )
    payload: dict[str, object] = {
        "id": candidate.id,
        "topic_id": candidate.topic_id,
        "template_id": candidate.template_id,
        "type": candidate.type,
        "text": candidate.text,
        "options": [asdict(option) for option in candidate.options],
        "correct_option_id": candidate.correct_option_id,
        "correct_value": asdict(candidate.correct_value),
        "correct_answer": correct.text,
        "explanation": candidate.explanation,
        "difficulty": candidate.difficulty,
        "subject_id": candidate.subject_id,
        "property_id": candidate.semantic_goal.property_id,
        "source_property_ids": fact.source_property_ids if fact is not None else (),
        "subject_revision": fact.subject_revision
        if fact is not None
        else (source.entity_revision if source is not None else None),
        "qualifiers": [
            asdict(qualifier)
            for qualifier in (
                fact.qualifiers
                if fact is not None
                else (image.qualifiers if image is not None else ())
            )
        ],
        "source_fact_ids": candidate.source_fact_ids,
        "answer_evidence_ids": fact.evidence_ids
        if fact is not None
        else (correct.provenance.evidence_ids),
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
        "semantic_goal": goal,
        "origin": asdict(candidate.origin),
        "schema_version": candidate.schema_version,
    }
    if source is not None:
        payload.update(
            {
                "fact": None if fact is None else asdict(fact),
                "image_source_id": source.id,
                "resource": source.resource,
                "sha256": source.sha256,
                "mime": source.mime,
                "width": source.width,
                "height": source.height,
                "author": source.author,
                "license": source.license,
                "entity_id": source.entity_id,
                "image_evidence_ids": source.evidence_ids,
                "entity_evidence_ids": tuple(
                    sorted(
                        set(correct.provenance.evidence_ids) - set(source.evidence_ids)
                    )
                ),
            }
        )
    return payload


def encode_value(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Unsupported serialization type: {type(value).__name__}")


def report_payload(report: TextGenerationReport | ImageGenerationReport) -> dict:
    result = asdict(report)
    result["reason_counts"] = dict(
        sorted(Counter(issue.code for issue in report.issues).items())
    )
    return result


async def diagnose(
    provider: MaterialsProvider,
    *,
    seed: int,
    topic_id: str | None = None,
    mechanic: Literal["text", "image", "all", "package"] = "text",
) -> None:
    ids = (
        (topic_id,)
        if topic_id is not None
        else tuple(topic.id for topic in await provider.list_topics())
    )
    for key in ids:
        bundle = await provider.load(key)
        if bundle.origin.kind == "real":
            for image in bundle.images:
                await provider.read_image(image)
        normalized = normalize_materials(bundle)
        if mechanic == "text":
            text_result = generate_text_candidates(normalized.snapshot, seed=seed)
            report = report_payload(text_result.report)
            candidates = text_result.candidates
        elif mechanic == "image":
            image_result = generate_image_candidates(normalized.snapshot, seed=seed)
            report = report_payload(image_result.report)
            candidates = image_result.candidates
        else:
            text_result = generate_text_candidates(normalized.snapshot, seed=seed)
            image_result = generate_image_candidates(normalized.snapshot, seed=seed)
            candidates = (*text_result.candidates, *image_result.candidates)
            report = {
                "text": report_payload(text_result.report),
                "image": report_payload(image_result.report),
                "total_candidates": len(candidates),
            }
        payload = {
            "topic_id": bundle.topic.id,
            "title": bundle.topic.title,
            "seed": seed,
            "origin": asdict(bundle.origin),
            "normalization": normalization_summary(normalized),
            "generation": report,
            "candidates": [candidate_payload(candidate) for candidate in candidates],
        }
        if mechanic == "package":
            try:
                package = compose_package(key, candidates, seed=seed)
                validate_package(package, normalized.snapshot)
            except InsufficientMaterials as exc:
                payload["package"] = {
                    "status": "insufficient_materials",
                    "text_count": exc.text_count,
                    "image_count": exc.image_count,
                    "reason": str(exc),
                }
            else:
                payload["package"] = {
                    "status": "validated",
                    "quizzes": [
                        {
                            "variant": quiz.variant,
                            "question_ids": [q.id for q in quiz.questions],
                            "difficulty": dict(
                                Counter(int(q.difficulty) for q in quiz.questions)
                            ),
                            "mechanics": dict(Counter(q.type for q in quiz.questions)),
                        }
                        for quiz in package.quizzes
                    ],
                }
        sys.stdout.write(
            json.dumps(payload, ensure_ascii=False, default=encode_value) + "\n"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--synthetic", action="store_true")
    sources.add_argument("--real-offline", action="store_true")
    parser.add_argument("--negative", action="store_true")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--topic", help="Topic ID or synthetic slug")
    parser.add_argument(
        "--mechanic", choices=("text", "image", "all", "package"), default="text"
    )
    args = parser.parse_args()
    if args.real_offline and args.negative:
        parser.error("--negative requires --synthetic")
    provider: MaterialsProvider = (
        WikimediaProvider()
        if args.real_offline
        else FixtureProvider(collection="negative" if args.negative else "topics")
    )
    topic_id = args.topic
    if (
        topic_id is not None
        and not args.real_offline
        and not topic_id.startswith("synthetic:")
    ):
        topic_id = f"synthetic:{topic_id}"
    asyncio.run(
        diagnose(provider, seed=args.seed, topic_id=topic_id, mechanic=args.mechanic)
    )


if __name__ == "__main__":
    main()
