"""Read the captured, offline Wikimedia material bundle."""

import asyncio
import hashlib
import re
from pathlib import Path

from pydantic import BaseModel

from backend.app.domain.enums import SourceType
from backend.app.infrastructure.files.wikimedia_media import validate_image

FIXTURE_DIR = Path(__file__).resolve().parents[3] / "fixtures" / "wikimedia"


class DemoMaterial(BaseModel):
    type: SourceType
    title: str
    url: str
    content: str | None
    metadata: dict
    license: str | None
    author: str | None
    media_path: str | None


class DemoTopic(BaseModel):
    title: str
    category: str
    page_id: int
    entity_id: str
    source_url: str
    assessment: dict
    materials: list[DemoMaterial]


class DemoBundle(BaseModel):
    captured_at: str
    topics: list[DemoTopic]


def _load(directory: Path) -> DemoBundle:
    bundle = DemoBundle.model_validate_json(
        (directory / "materials.json").read_text(encoding="utf-8")
    )
    for topic in bundle.topics:
        for material in topic.materials:
            if material.type != SourceType.IMAGE:
                continue
            name = material.media_path
            if not name or not re.fullmatch(r"[a-f0-9]{64}\.(jpg|png|webp)", name):
                raise ValueError("Invalid demo media filename")
            data = (directory / "media" / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != name.split(".")[0]:
                raise ValueError("Demo media checksum mismatch")
            validate_image(
                data,
                material.metadata["mime"],
                (material.metadata["width"], material.metadata["height"]),
            )
    return bundle


async def load_demo_materials(directory: Path = FIXTURE_DIR) -> DemoBundle:
    return await asyncio.to_thread(_load, directory)
