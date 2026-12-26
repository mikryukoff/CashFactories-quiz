"""Resolve an explicit topic namespace, never substitute another data source."""

import asyncio
import hashlib
from dataclasses import replace
from pathlib import Path

from backend.app.application.exceptions import InsufficientGenerationMaterialsError
from backend.app.domain.enums import SourceType
from backend.app.domain.models.generation_materials import (
    MaterialImage,
    MaterialsBundle,
    MaterialsProvider,
    MaterialTopic,
)
from backend.app.infrastructure.db.database import get_session_factory
from backend.app.infrastructure.files.wikimedia_archive import (
    ARCHIVE,
    LIVE,
    OFFLINE,
    decode,
    index,
    offline_bundle,
    read_portrait,
)
from backend.app.infrastructure.repositories.source_repository import SourceRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository
from backend.app.shared.exceptions import ValidationError


class WikimediaProvider:
    def __init__(self, media_root: Path | None = None, archive: Path = ARCHIVE) -> None:
        self.archive = archive
        self.media_root = media_root

    async def list_topics(self) -> tuple[MaterialTopic, ...]:
        ids = await asyncio.to_thread(index, self.archive)
        return tuple([(await self.load(key)).topic for key in ids["topics"]])

    async def load(self, topic_id: str) -> MaterialsBundle:
        if OFFLINE.fullmatch(topic_id):
            return await asyncio.to_thread(offline_bundle, topic_id, self.archive)
        if not LIVE.fullmatch(topic_id) or self.media_root is None:
            raise ValidationError("Unknown real topic")
        async with get_session_factory()() as session:
            topic = await TopicRepository(session).get_by_external_id(topic_id)
            rows = (
                await SourceRepository(session).list_for_topic(topic.id)
                if topic
                else []
            )
            latest = next(
                (
                    row.source_metadata
                    for row in reversed(rows)
                    if row.type == SourceType.ARTICLE
                    and row.source_metadata.get("format") == "plain_text_extract"
                ),
                {},
            )
        raw = latest.get("snapshot")
        if not isinstance(raw, str):
            raise InsufficientGenerationMaterialsError(
                "Refresh Wikimedia materials",
                details={"text_count": 0, "image_count": 0},
            )
        data = raw.encode()
        if hashlib.sha256(data).hexdigest() != latest.get("snapshot_hash"):
            raise ValidationError("Invalid snapshot checksum")
        manifest = await asyncio.to_thread(index, self.archive)
        return await asyncio.to_thread(decode, data, topic_id, manifest["portraits"])

    async def read_image(self, image: MaterialImage) -> bytes:
        if image.resource.startswith("live/"):
            if self.media_root is None:
                raise ValidationError("Live media unavailable")
            return await asyncio.to_thread(
                read_portrait,
                replace(image, resource=image.resource[5:]),
                self.media_root,
            )
        return await asyncio.to_thread(read_portrait, image, self.archive / "media")


class TopicMaterials:
    def __init__(self, synthetic: MaterialsProvider, real: WikimediaProvider) -> None:
        self.synthetic = synthetic
        self.real = real

    async def list_topics(self) -> tuple[MaterialTopic, ...]:
        return (*await self.synthetic.list_topics(), *await self.real.list_topics())

    async def load(self, topic_id: str) -> MaterialsBundle:
        provider = self.synthetic if topic_id.startswith("synthetic:") else self.real
        return await provider.load(topic_id)

    async def read_image(self, image: MaterialImage) -> bytes:
        provider = self.synthetic if image.id.startswith("synthetic:") else self.real
        return await provider.read_image(image)
