"""Bounded, versioned Wikimedia inputs. No HTTP or database access."""

import hashlib
import json
import re
from pathlib import Path

from pydantic import TypeAdapter

from backend.app.domain.models.generation_materials import (
    DateValue,
    EntityValue,
    MaterialImage,
    MaterialsBundle,
)
from backend.app.domain.wikimedia_evidence import citation, life_date
from backend.app.infrastructure.clients.http import WikimediaError, safe_url
from backend.app.infrastructure.files.wikimedia_media import validate_image
from backend.app.shared.exceptions import ValidationError

ARCHIVE = Path(__file__).resolve().parents[3] / "fixtures" / "wikimedia"
BUNDLE = TypeAdapter(MaterialsBundle)
OFFLINE = re.compile(r"offline:ru:([1-9][0-9]*)")
LIVE = re.compile(r"wiki:ru:([1-9][0-9]*)")


def bounded(path: Path, root: Path, limit: int) -> bytes:
    try:
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValidationError("Invalid Wikimedia path")
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
    except OSError as exc:
        raise ValidationError("Wikimedia file unavailable") from exc
    if len(raw) > limit:
        raise ValidationError("Wikimedia file too large")
    return raw


def index(root: Path = ARCHIVE) -> dict:
    try:
        manifest = json.loads(bounded(root / "verified" / "index.json", root, 20000))
        for name, pattern in (
            ("topics", OFFLINE),
            ("portraits", re.compile(r"Q[1-9]\d*")),
        ):
            entries = manifest[name]
            if not isinstance(entries, dict) or not entries:
                raise ValueError
            for key, digest in entries.items():
                if not pattern.fullmatch(key) or not re.fullmatch(
                    "[a-f0-9]{64}", digest
                ):
                    raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ValidationError("Invalid Wikimedia index") from exc
    return manifest


def read_portrait(image: MaterialImage, root: Path) -> bytes:
    if (
        not re.fullmatch(r"[a-f0-9]{64}\.(jpg|png|webp)", image.resource)
        or image.resource.split(".")[0] != image.sha256
    ):
        raise ValidationError("Invalid portrait resource")
    data = bounded(root / image.resource, root, 250_000)
    try:
        _, w, h = validate_image(data, image.mime, (image.width, image.height))
    except WikimediaError as exc:
        raise ValidationError("Invalid Wikimedia portrait") from exc
    if (w, h) != (image.width, image.height) or hashlib.sha256(
        data
    ).hexdigest() != image.sha256:
        raise ValidationError("Wikimedia portrait checksum or dimensions differ")
    return data


def verify(bundle: MaterialsBundle, topic_id: str, reviewed: dict[str, str]) -> None:
    provider = "wikimedia-offline" if OFFLINE.fullmatch(topic_id) else "wikimedia-live"
    origin = bundle.origin
    entities = {e.id: e for e in bundle.entities}
    proofs = {e.id: e for e in bundle.evidence}
    if (
        origin.kind != "real"
        or origin.provider != provider
        or origin.dataset_id != topic_id
        or bundle.topic.id != topic_id
        or len(entities) != len(bundle.entities)
        or len(proofs) != len(bundle.evidence)
        or entities[bundle.topic.root_entity_id].revision != origin.revision
    ):
        raise ValueError("Wrong origin")
    for proof in proofs.values():
        if (
            proof.revision != entities[proof.subject_id].revision
            or not proof.revision.isdigit()
        ):
            raise ValueError("Revision mismatch")
        safe_url(
            proof.locator.split("#")[0],
            {
                "www.wikidata.org",
                "ru.wikipedia.org",
                "en.wikipedia.org",
                "commons.wikimedia.org",
            },
        )
    for fact in bundle.facts:
        ev = proofs["claim:" + fact.id]
        raw: dict = dict(ev.references[0])
        if (
            ev.id not in fact.evidence_ids
            or ev.subject_id != fact.subject_id
            or ev.revision != fact.subject_revision
            or not fact.id.upper().startswith(fact.subject_id + "$")
            or raw["statement_id"] != fact.id
            or raw["property_id"] != fact.property_id
            or not raw["group"]["complete"]
            or not any(citation(r) for r in raw["references"])
        ):
            raise ValueError("Unverified claim")
        if isinstance(fact.value, DateValue):
            quote = proofs["article:" + fact.id]
            if (
                quote.id not in fact.evidence_ids
                or quote.subject_id != ev.subject_id
                or quote.locator != raw["article"]["url"]
                or quote.excerpt != raw["article"]["excerpt"]
                or not life_date(quote.excerpt, fact.property_id, fact.value.value)
                or raw["value"]["time"][1:11] != fact.value.value
            ):
                raise ValueError("Unsupported article date")
        elif isinstance(fact.value, EntityValue):
            target = entities[fact.value.entity_id]
            inverse = raw["inverse"]
            prop = {"P22": "P40", "P25": "P40", "P26": "P26"}[fact.property_id]
            if (
                raw["value"]["id"] != target.id
                or str(raw["revision"]) != target.revision
                or not inverse["id"].upper().startswith(target.id + "$")
                or inverse["mainsnak"]["property"] != prop
                or inverse["rank"] not in {"normal", "preferred"}
                or inverse["mainsnak"]["datavalue"]["value"]["id"] != fact.subject_id
            ):
                raise ValueError("Invalid relation")
        else:
            raise ValueError("Unknown verification policy")
    for image in bundle.images:
        if image.resource.startswith("live/") != bool(LIVE.fullmatch(topic_id)):
            raise ValueError("Wrong media origin")
        ev = proofs[image.evidence_ids[0]]
        info = dict(ev.references[0])
        if (
            image.license not in {"Public domain", "CC0"}
            or not image.author
            or ev.author != image.author
            or ev.license != image.license
            or ev.subject_id != image.entity_id
            or image.entity_revision != ev.revision
            or info["statement_id"] != image.id
            or info["entity_id"] != image.entity_id
            or info["sha256"] != image.sha256
            or reviewed.get(image.entity_id) != image.sha256
        ):
            raise ValueError("Unreviewed portrait")


def decode(raw: bytes, topic_id: str, reviewed: dict[str, str]) -> MaterialsBundle:
    try:
        if len(raw) > 2_000_000:
            raise ValueError
        bundle = BUNDLE.validate_json(raw, strict=True, extra="forbid")
        verify(bundle, topic_id, reviewed)
        return bundle
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        WikimediaError,
    ) as exc:
        raise ValidationError("Invalid Wikimedia snapshot") from exc


def offline_bundle(topic_id: str, root: Path = ARCHIVE) -> MaterialsBundle:
    manifest = index(root)
    if not (match := OFFLINE.fullmatch(topic_id)):
        raise ValidationError("Invalid Wikimedia topic")
    raw = bounded(root / "verified" / f"{match[1]}.json", root, 2_000_000)
    if hashlib.sha256(raw).hexdigest() != manifest["topics"].get(topic_id):
        raise ValidationError("Wikimedia snapshot checksum mismatch")
    return decode(raw, topic_id, manifest["portraits"])
