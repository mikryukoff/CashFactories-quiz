"""Shared checks for a provider snapshot's identifiers and evidence origin."""

from backend.app.domain.models.generation_materials import (
    MaterialEvidence,
    MaterialOrigin,
    MaterialTopic,
)


def record_belongs(origin: MaterialOrigin, identifier: str) -> bool:
    if origin.kind == "synthetic":
        prefix = origin.dataset_id + "/"
        return identifier.startswith(prefix) and identifier != prefix
    return bool(identifier.strip()) and not identifier.startswith("synthetic:")


def origin_matches(
    origin: MaterialOrigin, topic: MaterialTopic, schema_version: int
) -> bool:
    valid = (
        schema_version == 1
        and origin.kind in ("synthetic", "real")
        and bool(topic.id.strip() and topic.title.strip())
        and bool(
            origin.provider.strip()
            and origin.dataset_id.strip()
            and origin.revision.strip()
        )
        and record_belongs(origin, topic.root_entity_id)
    )
    if origin.kind == "synthetic":
        return (
            valid
            and origin.dataset_id.startswith("synthetic:")
            and origin.dataset_id == topic.id
        )
    return (
        valid
        and not origin.dataset_id.startswith("synthetic:")
        and not topic.id.startswith("synthetic:")
    )


def evidence_belongs(origin: MaterialOrigin, item: MaterialEvidence) -> bool:
    if not record_belongs(origin, item.id) or not record_belongs(
        origin, item.subject_id
    ):
        return False
    if origin.kind == "synthetic":
        slug = origin.dataset_id.removeprefix("synthetic:")
        return (
            item.locator == f"synthetic:{slug}.json#{item.id}" and not item.references
        )
    return bool(item.locator.strip()) and not item.locator.startswith("synthetic:")
