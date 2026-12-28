import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from backend.app.domain.material_normalizer import normalize_materials
from backend.app.infrastructure.files.wikimedia_archive import (
    ARCHIVE,
    BUNDLE,
    decode,
    index,
    offline_bundle,
    read_portrait,
)
from backend.app.shared.exceptions import ValidationError


@pytest.mark.parametrize("key", list(index()["topics"]))
def test_offline_evidence_and_media(key: str) -> None:
    b = offline_bundle(key)
    snap = normalize_materials(b).snapshot
    assert snap.origin.kind == "real" and len(snap.facts) >= 25
    assert all(e.id.startswith("Q") and e.revision.isdigit() for e in snap.entities)
    assert all(read_portrait(i, ARCHIVE / "media") for i in b.images)
    assert len(b.images) >= 2


def test_corrupt_files(tmp_path: Path) -> None:
    key = next(iter(index()["topics"]))
    root = tmp_path / "wikimedia"
    shutil.copytree(ARCHIVE / "verified", root / "verified")
    bundle = offline_bundle(key, root)
    (root / "verified" / (key.split(":")[-1] + ".json")).write_bytes(b"{}")
    with pytest.raises(ValidationError, match="checksum"):
        offline_bundle(key, root)
    image = bundle.images[0]
    (root / image.resource).write_bytes(b"bad image")
    with pytest.raises(ValidationError):
        read_portrait(image, root)
    for broken in (b"{", b'{"topics": {}, "portraits": []}'):
        (root / "verified" / "index.json").write_bytes(broken)
        with pytest.raises(ValidationError, match="index"):
            index(root)


@pytest.mark.parametrize(
    "field", ["revision", "references", "license", "subject", "origin", "inverse"]
)
def test_modified_evidence(field: str) -> None:
    key = next(iter(index()["topics"]))
    b = offline_bundle(key)
    if field == "origin":
        b = replace(b, origin=replace(b.origin, kind="synthetic"))
    elif field == "inverse":
        raw = next(
            e.references[0]
            for e in b.evidence
            if e.id.startswith("claim:") and "inverse" in e.references[0]
        )
        raw["inverse"]["mainsnak"]["property"] = "P31"
    elif field in ("revision", "references"):
        bad = next(e for e in b.evidence if e.id.startswith("claim:"))
        new = (
            replace(bad, revision="0")
            if field == "revision"
            else replace(bad, references=())
        )
        b = replace(b, evidence=tuple(new if e == bad else e for e in b.evidence))
    else:
        im = b.images[0]
        new_image = (
            replace(im, license="CC BY 4.0")
            if field == "license"
            else replace(im, entity_id="Q1")
        )
        b = replace(b, images=(new_image,))
    with pytest.raises(ValidationError):
        decode(BUNDLE.dump_json(b), key, index()["portraits"])


@pytest.mark.parametrize("change", ["date", "target", "version", "media"])
def test_snapshot_cannot_mix_versions(change: str) -> None:
    key = next(iter(index()["topics"]))
    bundle = offline_bundle(key)
    claims = [e.references[0] for e in bundle.evidence if e.id.startswith("claim:")]
    if change == "date":
        next(c for c in claims if "article" in c)["article"]["excerpt"] = "Other"
    elif change == "media":
        image = replace(bundle.images[0], resource="live/" + bundle.images[0].resource)
        bundle = replace(bundle, images=(image,))
    else:
        claim = next(c for c in claims if "inverse" in c)
        if change == "target":
            claim["value"]["id"] = "Q1"
        else:
            claim["revision"] = 0
    with pytest.raises(ValidationError):
        decode(BUNDLE.dump_json(bundle), key, index()["portraits"])


async def test_provider_rejects_unknown_namespace() -> None:
    from backend.app.application.services.material_provider import WikimediaProvider

    provider = WikimediaProvider()
    topics = await provider.list_topics()
    assert {t.id for t in topics} == set(index()["topics"])
    for topic in topics:
        bundle = await provider.load(topic.id)
        assert await provider.read_image(bundle.images[0])
    for invalid in ("synthetic:biography", "offline:ru:../1", "wiki:ru:1"):
        with pytest.raises(ValidationError):
            await provider.load(invalid)


def test_live_date_rejects_disagreement_between_editions() -> None:
    from backend.app.application.services.real_materials import corroboration, person
    from backend.app.infrastructure.clients.dto import Entity, Page

    bundle = offline_bundle("offline:ru:9715")
    qid = bundle.topic.root_entity_id
    proof = next(e for e in bundle.evidence if e.id == "entity:" + qid)
    raw = dict(proof.references[0])
    subject = Entity(
        id=qid,
        lastrevid=int(proof.revision),
        labels=raw["labels"],
        aliases=raw["aliases"],
        claims={"P31": [raw["P31"]], "P21": [raw["P21"]]},
    )
    assert person(subject)
    subject.claims["P21"] = []
    assert person(subject) is None
    fact = next(
        f for f in bundle.facts if f.subject_id == qid and f.property_id == "P569"
    )
    quote = next(e for e in bundle.evidence if e.id == "article:" + fact.id)
    page = Page(
        pageid=int(quote.references[0]["page_id"]),
        ns=0,
        title=bundle.topic.title,
        fullurl=quote.locator,
        lastrevid=int(quote.references[0]["oldid"]),
        extract=quote.excerpt,
    )
    meta = {"property_id": "P569", "subject_id": qid, "value_display": "1809-02-12"}
    editions = {"ru": {qid: page}}
    match = corroboration(meta, {}, editions)
    assert match and match["article"]["url"] == quote.locator
    editions["en"] = {
        qid: page.model_copy(
            update={"extract": "Charles Darwin (13 February 1809 – 19 April 1882)"}
        )
    }
    assert corroboration(meta, {}, editions) is None
