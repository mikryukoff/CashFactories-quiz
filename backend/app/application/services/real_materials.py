"""Project a reviewed subset of a Wikimedia report onto the common contract."""

from collections import defaultdict
from dataclasses import replace
from typing import Any

from backend.app.application.services.source_service import MaterialReport, label
from backend.app.domain.enums import SourceType
from backend.app.domain.models.generation_materials import (
    DateValue,
    EntityPool,
    EntityValue,
    MaterialEntity,
    MaterialEvidence,
    MaterialFact,
    MaterialImage,
    MaterialOrigin,
    MaterialsBundle,
    MaterialTopic,
    PropertyContext,
    Qualifier,
)
from backend.app.domain.wikimedia_evidence import (
    citation,
    life_date,
    subject_category,
    targets,
)
from backend.app.infrastructure.clients.dto import Entity, Page
from backend.app.infrastructure.clients.wikipedia import WikipediaClient


def wd_url(e: Entity, p: str) -> str:
    return f"https://www.wikidata.org/w/index.php?oldid={e.lastrevid}#{p}"


def date_value(display: str) -> DateValue:
    return DateValue(
        "date",
        display,
        "day" if len(display) == 10 else "month" if len(display) == 7 else "year",
    )


def aliases(e: Entity) -> tuple[str, ...]:
    result = set()
    for lang in ("ru", "en"):
        for item in [e.labels.get(lang), *e.aliases.get(lang, [])]:
            if (
                isinstance(item, dict)
                and isinstance(v := item.get("value"), str)
                and v.strip()
                and v != label(e)
            ):
                result.add(v)
    return tuple(sorted(result))


def person(e: Entity) -> tuple[MaterialEntity, MaterialEvidence, str] | None:
    types = targets(e.claims, "P31")
    sex = targets(e.claims, "P21")
    if (
        not e.lastrevid
        or not label(e)
        or set(types) != {"Q5"}
        or len(sex) != 1
        or not sex.keys() <= {"Q6581097", "Q6581072"}
    ):
        return None
    key = f"entity:{e.id}"
    proof = MaterialEvidence(
        key,
        SourceType.FACT,
        wd_url(e, "P31"),
        e.id,
        str(e.lastrevid),
        f"{label(e)} ({e.id}) — человек (P31 = Q5).",
        "Wikidata contributors",
        "CC0",
        (
            {
                "P31": types["Q5"],
                "P21": next(iter(sex.values())),
                "labels": e.labels,
                "aliases": e.aliases,
            },
        ),
    )
    display = label(e)
    other_names = aliases(e)
    title = e.sitelinks.get("ruwiki", {}).get("title")
    if isinstance(title, str) and title.startswith(display + " ("):
        other_names = tuple(sorted(set(other_names) | {display}))
        display = title
    return (
        MaterialEntity(e.id, display, "person", other_names, str(e.lastrevid), (key,)),
        proof,
        next(iter(sex)),
    )


def corroboration(
    m: dict, entities: dict[str, Entity], pages: dict[str, dict[str, Page]]
) -> dict | None:
    p = m["property_id"]
    q = m["subject_id"]
    if p in ("P569", "P570"):
        matches = []
        for lang, edition in pages.items():
            if q not in edition:
                continue
            page = edition[q]
            verdict = life_date(page.extract, p, m["value_display"])
            if verdict is False:
                return None
            if verdict:
                matches.append(
                    {
                        "url": f"https://{lang}.wikipedia.org/w/index.php?oldid={page.lastrevid}",
                        "page_id": page.pageid,
                        "oldid": page.lastrevid,
                        "excerpt": page.extract[:650],
                    }
                )
        if not matches:
            return None
        return {"article": matches[0]}
    target = m["value"]["id"]
    other = entities.get(target)
    if not other or other.id == q:
        return None
    inverse = "P26" if p == "P26" else "P40"
    reverse = targets(other.claims, inverse).get(q)
    if not reverse or not str(reverse.get("id")).upper().startswith(other.id + "$"):
        return None
    if p == "P26":
        for key, item in m["qualifiers"].items():
            group = reverse.get("qualifiers", {}).get(key, [])
            if (
                len(group) != 1
                or group[0].get("datavalue", {}).get("value") != item["value"]
            ):
                return None
    else:
        expected = "Q6581097" if p == "P22" else "Q6581072"
        if set(targets(other.claims, "P21")) != {expected}:
            return None
    return {
        "inverse": reverse,
        "revision": other.lastrevid,
        "url": wd_url(other, inverse),
    }


async def checked_bundle(
    page: Page, report: MaterialReport, wp: WikipediaClient, *, offline: bool
) -> MaterialsBundle:
    root = report.entities[0]
    prefix = "offline:ru" if offline else "wiki:ru"
    topic = MaterialTopic(
        f"{prefix}:{page.pageid}",
        root.id,
        page.title,
        page.extract[:600],
        subject_category(root.claims),
    )
    proofs = []
    people = []
    groups = defaultdict(list)
    directory = {}
    for e in report.entities:
        entry = person(e)
        if entry:
            item, proof, gender = entry
            directory[e.id] = e
            people.append(item)
            proofs.append(proof)
            groups[gender].append(e.id)
    pools = tuple(
        EntityPool("person:" + key, "person", tuple(ids))
        for key, ids in sorted(groups.items())
    )
    pages = {
        "ru": {root.id: page, **await wp.introductions(report.entities[1:], "ru")},
        "en": await wp.introductions(report.entities, "en"),
    }
    facts = []
    contexts = []
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for src in report.materials:
        meta: dict[str, Any] = src.metadata
        if meta.get("subject_id") in directory and meta.get("property_id") in {
            "P569",
            "P570",
            "P22",
            "P25",
            "P26",
        }:
            grouped[meta["subject_id"], meta["property_id"]].append(meta)
    for (q, p), rows in grouped.items():
        e = directory[q]
        rev = str(e.lastrevid)
        if len(rows) != 1 or not rows[0]["group"]["complete"]:
            report.rejected["conflicting_or_incomplete"] += 1
            continue
        m = rows[0]
        sid = m["statement_id"]
        if m["entity_revision"] != e.lastrevid or not any(
            citation(v) for v in m["references"]
        ):
            report.rejected["unverified_reference"] += 1
            continue
        check = corroboration(m, directory, pages)
        if not check:
            report.rejected["no_corroboration"] += 1
            continue
        keys = ["claim:" + sid]
        if "article" in check:
            article = check["article"]
            keys.append("article:" + sid)
            proofs.append(
                MaterialEvidence(
                    keys[-1],
                    SourceType.ARTICLE,
                    article["url"],
                    q,
                    rev,
                    article["excerpt"],
                    "Wikipedia contributors",
                    "CC BY-SA 4.0",
                    (
                        {
                            "oldid": article["oldid"],
                            "page_id": article["page_id"],
                            "statement_id": sid,
                        },
                    ),
                )
            )
        proof_data = {
            key: m[key]
            for key in (
                "statement_id",
                "rank",
                "property_id",
                "value",
                "raw_qualifiers",
                "group",
                "path",
                "references",
            )
        }
        proof_data["attributions"] = [
            idx for idx, v in enumerate(m["references"]) if citation(v)
        ]
        proof_data.update(check)
        excerpt = f"{label(e)} — {m['property_label']}: {m['value_display']}."
        proofs.append(
            MaterialEvidence(
                keys[0],
                SourceType.FACT,
                wd_url(e, p),
                q,
                rev,
                excerpt,
                "Wikidata contributors",
                "CC0",
                (proof_data,),
            )
        )
        value = (
            date_value(m["value_display"])
            if p in ("P569", "P570")
            else EntityValue("entity", m["value"]["id"])
        )
        qualifiers = tuple(
            Qualifier(k, date_value(v["display"])) for k, v in m["qualifiers"].items()
        )
        facts.append(
            MaterialFact(sid, q, p, value, rev, tuple(keys), qualifiers, m["rank"])
        )
        contexts.append(PropertyContext(q, p, m["property_label"], "single", True, rev))
    origin = MaterialOrigin(
        "real",
        "wikimedia-offline" if offline else "wikimedia-live",
        topic.id,
        str(root.lastrevid),
    )
    return MaterialsBundle(
        1,
        topic,
        origin,
        tuple(people),
        tuple(facts),
        tuple(contexts),
        (),
        pools,
        tuple(proofs),
    )


def with_portraits(
    bundle: MaterialsBundle, report: MaterialReport, reviewed: dict[str, str]
) -> MaterialsBundle:
    proofs = list(bundle.evidence)
    images = []
    by_id = {e.id: e for e in bundle.entities}
    for m in report.materials:
        if m.type != SourceType.IMAGE or not m.media_path:
            continue
        d: dict[str, Any] = m.metadata
        q = d["entity_id"]
        e = by_id.get(q)
        if (
            not e
            or reviewed.get(q) != d["sha256"]
            or str(d["entity_revision"]) != e.revision
            or not m.author
            or m.license not in {"Public domain", "CC0"}
        ):
            report.rejected["unreviewed_portrait"] += 1
            continue
        sid = d["statement_id"]
        key = "commons:" + sid
        url = f"https://commons.wikimedia.org/w/index.php?oldid={d['commons_revision']}"
        proofs.append(
            MaterialEvidence(
                key,
                SourceType.IMAGE,
                url,
                q,
                e.revision,
                f"{e.label} — {m.title}",
                m.author,
                m.license,
                ({**d, "source": m.url},),
            )
        )
        images.append(
            MaterialImage(
                sid,
                q,
                e.revision,
                (key,),
                m.media_path,
                d["sha256"],
                d["mime"],
                d["width"],
                d["height"],
                m.license,
                m.author,
            )
        )
    return replace(bundle, images=tuple(images), evidence=tuple(proofs))
