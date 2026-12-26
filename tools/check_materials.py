"""Diagnose local material snapshots without generating questions."""

import argparse
import asyncio
import json
import sys
from collections import Counter
from dataclasses import asdict

from backend.app.application.services.material_provider import WikimediaProvider
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import MaterialsProvider
from backend.app.domain.models.normalized_materials import NormalizationResult
from backend.app.infrastructure.files.fixture_provider import FixtureProvider


def normalization_summary(result: NormalizationResult) -> dict[str, object]:
    snapshot, report = result.snapshot, result.report
    return {
        "input_facts": report.input_facts,
        "usable_facts": report.usable_facts,
        "merged_duplicates": report.merged_duplicates,
        "rejected_facts": report.rejected_facts,
        "conflicting_groups": sum(g.status == "conflicting" for g in snapshot.groups),
        "ambiguous_groups": sum(g.status == "ambiguous" for g in snapshot.groups),
        "incomplete_groups": sum(not g.complete for g in snapshot.groups),
        "multiple_groups": sum(g.cardinality == "multiple" for g in snapshot.groups),
        "reachable_entities": len(snapshot.reachable_entity_ids),
        "relations": len(snapshot.relations),
        "usable_images": report.usable_images,
        "rejected_images": report.rejected_images,
        "alias_collisions": len(snapshot.alias_collisions),
        "pools": [
            {
                "id": pool.id,
                "potential_distinct_count": pool.potential_distinct_count,
                "ambiguous_entity_ids": pool.ambiguous_entity_ids,
            }
            for pool in snapshot.pools
        ],
        "reason_counts": dict(
            sorted(Counter(issue.code for issue in report.issues).items())
        ),
        "issues": [asdict(issue) for issue in report.issues],
    }


async def diagnose(provider: MaterialsProvider, *, normalize: bool = False) -> None:
    for topic in await provider.list_topics():
        bundle = await provider.load(topic.id)
        for image in bundle.images:
            await provider.read_image(image)
        summary: dict[str, object] = {
            "topic_id": topic.id,
            "title": topic.title,
            "category": topic.category,
            "facts": len(bundle.facts),
            "properties": len({fact.property_id for fact in bundle.facts}),
            "entities": len(bundle.entities),
            "images": len(bundle.images),
            "entity_pools": len(bundle.pools),
            "origin": bundle.origin.kind,
            "provider": bundle.origin.provider,
            "dataset_id": bundle.origin.dataset_id,
            "revision": bundle.origin.revision,
            "schema_version": bundle.schema_version,
            "structural_check": "passed",
        }
        if normalize:
            summary["normalization"] = normalization_summary(
                normalize_materials(bundle)
            )
        sys.stdout.write(json.dumps(summary, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--synthetic", action="store_true")
    sources.add_argument("--real-offline", action="store_true")
    parser.add_argument("--negative", action="store_true")
    parser.add_argument("--normalize", action="store_true")
    args = parser.parse_args()
    if args.real_offline and args.negative:
        parser.error("--negative requires --synthetic")
    provider: MaterialsProvider = (
        WikimediaProvider()
        if args.real_offline
        else FixtureProvider(collection="negative" if args.negative else "topics")
    )
    asyncio.run(diagnose(provider, normalize=args.normalize))


if __name__ == "__main__":
    main()
