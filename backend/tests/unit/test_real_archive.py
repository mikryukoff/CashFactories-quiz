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
