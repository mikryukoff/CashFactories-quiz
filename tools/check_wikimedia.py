"""Live material assessment and optional capture of a small offline bundle."""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from backend.app.application.services.topic_service import TopicService
from backend.app.config import get_config
from backend.app.domain.enums import SourceType
from backend.app.domain.models.materials import classify
from backend.app.infrastructure.clients.http import WikimediaHTTP, create_http_client
from backend.app.infrastructure.files.demo_materials import (
    FIXTURE_DIR,
    load_demo_materials,
)

TITLES = ("Москва", "Титаник (фильм, 1997)", "Альберт Эйнштейн", "Мона Лиза")


async def collect(capture: bool) -> None:
    topics = []
    async with create_http_client() as client:
        service = TopicService(WikimediaHTTP(client))
        for title in TITLES:
            page = await service.wikipedia.page(title)
            if page is None:
                raise RuntimeError(f"No Wikipedia page for {title}")
            entity_id = page.pageprops["wikibase_item"]
            entity = (await service.wikidata.entities([entity_id], claims=True))[
                entity_id
            ]
            report = await service.sources.collect(page, entity)
            await service.media.add_images(report, entity.id)
            fixture_materials = []
            for material in report.materials:
                entry = asdict(material)
                if material.type == SourceType.ARTICLE:
                    entry["content"] = (material.content or "")[:1200]
                    entry["metadata"]["fixture_excerpt"] = True
                elif material.type == SourceType.IMAGE:
                    path = (
                        Path(get_config().user_data.base_path)
                        / "media"
                        / str(material.media_path)
                    )
                    data = await asyncio.to_thread(path.read_bytes)
                    if len(data) > 250_000 or any(
                        m["type"] == "image" for m in fixture_materials
                    ):
                        continue
                    if capture:
                        target = FIXTURE_DIR / "media" / path.name
                        await asyncio.to_thread(
                            target.parent.mkdir, parents=True, exist_ok=True
                        )
                        await asyncio.to_thread(target.write_bytes, data)
                elif sum(m["type"] == "fact" for m in fixture_materials) >= 40:
                    continue
                fixture_materials.append(entry)
            topic = {
                "title": page.title,
                "category": classify(entity.claims),
                "page_id": page.pageid,
                "entity_id": entity.id,
                "source_url": page.fullurl,
                "assessment": report.assessment(),
                "materials": fixture_materials,
            }
            topics.append(topic)
            sys.stdout.write(
                json.dumps(
                    {k: v for k, v in topic.items() if k != "materials"},
                    ensure_ascii=True,
                )
                + "\n"
            )
    if capture:
        doc = {"captured_at": datetime.now(UTC).isoformat(), "topics": topics}
        await asyncio.to_thread(FIXTURE_DIR.mkdir, parents=True, exist_ok=True)
        file = FIXTURE_DIR / "materials.json"
        await asyncio.to_thread(
            file.write_text,
            json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        await load_demo_materials()
        sys.stdout.write("Captured fixture validated.\n")


async def main(demo: bool, capture: bool) -> None:
    if demo:
        bundle = await load_demo_materials()
        for topic in bundle.topics:
            sys.stdout.write(
                json.dumps(
                    {
                        "title": topic.title,
                        "category": topic.category,
                        "materials": len(topic.materials),
                        "assessment": topic.assessment,
                    },
                    ensure_ascii=True,
                )
                + "\n"
            )
    else:
        await collect(capture)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--demo", action="store_true")
    group.add_argument("--capture", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.demo, args.capture))
