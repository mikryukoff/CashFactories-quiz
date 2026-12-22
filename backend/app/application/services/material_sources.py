"""Persist normalized material evidence and verified content-addressed images."""

from collections.abc import Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.application.exceptions import InvalidGeneratedPackageError
from backend.app.domain.enums import SourceStatus
from backend.app.domain.models.generation_materials import MaterialImage
from backend.app.domain.models.normalized_materials import NormalizedSnapshot
from backend.app.infrastructure.clients.http import WikimediaError
from backend.app.infrastructure.db.models.catalog import SourceORM
from backend.app.infrastructure.files.wikimedia_media import store_material_image
from backend.app.infrastructure.repositories.source_repository import SourceRepository


def _json_value(value: object) -> object:
    """Serialize immutable evidence mappings and exact quantities into JSON."""
    if isinstance(value, Mapping):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    return value


async def prepare_material_images(
    root: Path, images: tuple[MaterialImage, ...], media: dict[str, bytes]
) -> dict[str, tuple[str, dict]]:
    image_metadata: dict[str, tuple[str, dict]] = {}
    for image in images:
        try:
            filename = await store_material_image(root, image, media[image.id])
        except WikimediaError as exc:
            raise InvalidGeneratedPackageError("Invalid material image") from exc
        for key in image.evidence_ids:
            image_metadata[key] = (filename, asdict(image))
    return image_metadata


async def save_material_sources(
    session: AsyncSession,
    topic_id: int,
    snapshot: NormalizedSnapshot,
    used: set[str],
    image_metadata: dict[str, tuple[str, dict]],
) -> dict[str, SourceORM]:
    now = datetime.now(UTC).replace(tzinfo=None)
    entities = {entity.id: entity for entity in snapshot.entities}
    proofs = [proof for proof in snapshot.evidence if proof.id in used]
    rows = []
    for proof in proofs:
        entity = entities[proof.subject_id]
        metadata: dict[str, object] = {
            "origin": asdict(snapshot.origin),
            "schema_version": snapshot.schema_version,
            "material_evidence_id": proof.id,
            "subject_id": proof.subject_id,
            "revision": proof.revision,
            "references": _json_value(proof.references),
            "entity": asdict(entity),
            "facts": _json_value(
                [
                    asdict(fact)
                    for fact in snapshot.facts
                    if proof.id in fact.evidence_ids
                ]
            ),
        }
        media_path = None
        license_name, author = proof.license, proof.author
        if proof.id in image_metadata:
            media_path, image_data = image_metadata[proof.id]
            metadata["image"] = image_data
            metadata["url"] = f"/media/{media_path}"
            metadata["sha256"] = image_data["sha256"]
            license_name, author = image_data["license"], image_data["author"]
        rows.append(
            SourceORM(
                topic_id=topic_id,
                type=proof.source_type,
                title=entity.label[:255],
                url=proof.locator,
                content=proof.excerpt,
                media_path=media_path,
                license=license_name,
                author=author,
                source_metadata=metadata,
                status=SourceStatus.READY,
                fetched_at=now,
            )
        )
    saved = await SourceRepository(session).add_versions(topic_id, rows)
    return {proof.id: row for proof, row in zip(proofs, saved, strict=True)}
