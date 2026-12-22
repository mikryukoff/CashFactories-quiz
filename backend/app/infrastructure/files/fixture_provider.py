"""Load explicitly synthetic generation snapshots from local JSON and media."""

import asyncio
import hashlib
import re
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from backend.app.domain.models.generation_materials import (
    MaterialImage,
    MaterialsBundle,
    MaterialsProvider,
    MaterialTopic,
)
from backend.app.infrastructure.clients.http import WikimediaError
from backend.app.infrastructure.files.wikimedia_media import validate_image
from backend.app.shared.exceptions import NotFoundError, ValidationError

FIXTURE_DIR = Path(__file__).resolve().parents[3] / "fixtures" / "synthetic"
_BUNDLE = TypeAdapter(MaterialsBundle)
_TOPIC_ID = re.compile(r"synthetic:([a-z0-9][a-z0-9-]*)")
_MEDIA_NAME = re.compile(r"[a-z0-9][a-z0-9-]*\.(jpg|png|webp)")


class FixtureProvider(MaterialsProvider):
    def __init__(
        self,
        root: Path = FIXTURE_DIR,
        *,
        collection: Literal["topics", "negative"] = "topics",
    ) -> None:
        if collection not in ("topics", "negative"):
            raise ValueError("Unknown fixture collection")
        self._directory = root / collection
        self._media = root / "media"

    async def list_topics(self) -> tuple[MaterialTopic, ...]:
        return await asyncio.to_thread(self._list_topics)

    def _list_topics(self) -> tuple[MaterialTopic, ...]:
        if not self._directory.is_dir():
            raise NotFoundError("Synthetic collection not found")
        return tuple(
            self._load(f"synthetic:{path.stem}").topic
            for path in sorted(self._directory.glob("*.json"))
        )

    async def load(self, topic_id: str) -> MaterialsBundle:
        return await asyncio.to_thread(self._load, topic_id)

    def _load(self, topic_id: str) -> MaterialsBundle:
        match = _TOPIC_ID.fullmatch(topic_id)
        if match is None:
            raise NotFoundError("Synthetic topic not found")
        path = self._directory / f"{match[1]}.json"
        if not path.resolve().is_relative_to(self._directory.resolve()):
            raise ValidationError("Invalid synthetic fixture path")
        try:
            raw = path.read_bytes()
        except FileNotFoundError as exc:
            raise NotFoundError("Synthetic topic not found") from exc
        except OSError as exc:
            raise ValidationError("Cannot read synthetic fixture") from exc
        try:
            bundle = _BUNDLE.validate_json(raw, strict=True, extra="forbid")
        except PydanticValidationError as exc:
            raise ValidationError("Invalid synthetic fixture structure") from exc
        self._check_origin(bundle, topic_id)
        for image in bundle.images:
            self._check_image(image)
        return bundle

    @staticmethod
    def _check_origin(bundle: MaterialsBundle, topic_id: str) -> None:
        origin = bundle.origin
        if (
            origin.kind != "synthetic"
            or origin.provider != "fixture"
            or origin.dataset_id != topic_id
            or bundle.topic.id != topic_id
            or not origin.revision.strip()
            or not bundle.topic.title.strip()
        ):
            raise ValidationError("Invalid synthetic fixture origin")
        prefix = f"{topic_id}/"
        ids = [
            *(entity.id for entity in bundle.entities),
            *(fact.id for fact in bundle.facts),
            *(image.id for image in bundle.images),
            *(pool.id for pool in bundle.pools),
            *(item.id for item in bundle.evidence),
        ]
        if (
            any(not key.startswith(prefix) or key == prefix for key in ids)
            or len(set(ids)) != len(ids)
            or not bundle.topic.root_entity_id.startswith(prefix)
        ):
            raise ValidationError("Invalid synthetic record identifier")
        slug = topic_id.removeprefix("synthetic:")
        if any(
            item.locator != f"synthetic:{slug}.json#{item.id}" or item.references
            for item in bundle.evidence
        ):
            raise ValidationError("Synthetic evidence must use a local locator")

    async def read_image(self, image: MaterialImage) -> bytes:
        return await asyncio.to_thread(self._check_image, image)

    def _check_image(self, image: MaterialImage) -> bytes:
        if not _MEDIA_NAME.fullmatch(image.resource):
            raise ValidationError("Invalid synthetic image resource")
        path = self._media / image.resource
        if not path.resolve().is_relative_to(self._media.resolve()):
            raise ValidationError("Invalid synthetic image path")
        try:
            with path.open("rb") as stream:
                data = stream.read(5_000_001)
        except OSError as exc:
            raise ValidationError("Cannot read synthetic image") from exc
        if (
            len(data) > 5_000_000
            or hashlib.sha256(data).hexdigest() != image.sha256
            or not image.author.strip()
            or not image.license.strip()
            or image.width <= 0
            or image.height <= 0
        ):
            raise ValidationError("Invalid synthetic image metadata")
        try:
            _, width, height = validate_image(
                data, image.mime, (image.width, image.height)
            )
        except WikimediaError as exc:
            raise ValidationError("Invalid synthetic image data") from exc
        if (width, height) != (image.width, image.height):
            raise ValidationError("Synthetic image dimensions differ")
        return data
