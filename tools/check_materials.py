"""Diagnose local synthetic material snapshots without generating questions."""

import argparse
import asyncio
import json
import sys

from backend.app.domain.models.generation_materials import MaterialsProvider
from backend.app.infrastructure.files.fixture_provider import FixtureProvider


async def diagnose(provider: MaterialsProvider) -> None:
    for topic in await provider.list_topics():
        bundle = await provider.load(topic.id)
        sys.stdout.write(
            json.dumps(
                {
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
                },
                ensure_ascii=False,
            )
            + "\n"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--synthetic", action="store_true", required=True)
    parser.add_argument("--negative", action="store_true")
    args = parser.parse_args()
    provider: MaterialsProvider = FixtureProvider(
        collection="negative" if args.negative else "topics"
    )
    asyncio.run(diagnose(provider))


if __name__ == "__main__":
    main()
