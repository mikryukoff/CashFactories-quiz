import json
from collections import Counter
from dataclasses import dataclass, field

from backend.app.domain.enums import SourceType
from backend.app.domain.models.facts import (
    Fact,
    best_statements,
    extract_facts,
    needed_labels,
)
from backend.app.infrastructure.clients.dto import Entity, Page
from backend.app.infrastructure.clients.http import collection_budget
from backend.app.infrastructure.clients.wikidata import WikidataClient


@dataclass(slots=True)
class Material:
    type: SourceType
    title: str
    url: str
    content: str | None
    metadata: dict[str, object]
    license: str | None = None
    author: str | None = None
    media_path: str | None = None


@dataclass(slots=True)
class MaterialReport:
    materials: list[Material] = field(default_factory=list)
    rejected: Counter[str] = field(default_factory=Counter)
    entities: list[Entity] = field(default_factory=list)

    directory: dict[str, Entity] = field(default_factory=dict)
    paths: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def fact_counts(self) -> tuple[int, int]:
        facts = [m for m in self.materials if m.type == SourceType.FACT]
        return len(facts), len({str(m.metadata["property_id"]) for m in facts})

    def assessment(self) -> dict[str, object]:
        fact_count, property_count = self.fact_counts()
        images = [m for m in self.materials if m.type == SourceType.IMAGE]
        reasons = []
        if fact_count < 5 or property_count < 3:
            reasons.append("Fewer than five facts or three distinct properties")
        if not images:
            reasons.append("No verified licensed images")
        return {
            "articles": sum(m.type == SourceType.ARTICLE for m in self.materials),
            "usable_facts": fact_count,
            "distinct_properties": property_count,
            "images": len(images),
            "rejected": dict(self.rejected),
            "shortcomings": reasons,
            "generation_5x5": "not evaluated until I03",
        }


def text_limit(value: str) -> str:
    return value.encode("utf-8")[:60000].decode("utf-8", errors="ignore")


def label(entity: Entity) -> str:
    for lang in ("ru", "en"):
        item = entity.labels.get(lang)
        if isinstance(item, dict) and isinstance(item.get("value"), str):
            return item["value"]
    return ""


# Only direct participants, relatives, authors and institutions. A second
# step follows family or creative work, never generic country/class links.
FIRST = (
    "P57",
    "P58",
    "P86",
    "P170",
    "P50",
    "P22",
    "P25",
    "P26",
    "P40",
    "P3373",
    "P161",
    "P162",
    "P344",
    "P1040",
    "P184",
    "P185",
    "P1066",
    "P802",
    "P195",
    "P69",
    "P108",
    "P800",
    "P19",
    "P36",
    "P17",
)
SECOND = ("P22", "P25", "P26", "P170", "P50", "P57")


def names(entity: Entity) -> dict:
    return {
        "id": entity.id,
        "revision": entity.lastrevid,
        "labels": entity.labels,
        "aliases": entity.aliases,
    }


class SourceService:
    def __init__(self, wikidata: WikidataClient) -> None:
        self.wikidata = wikidata

    async def collect(
        self, page: Page, root: Entity, *, expand: bool = True
    ) -> MaterialReport:
        with collection_budget():
            return await self._graph(page, root, expand)

    async def _graph(self, page: Page, root: Entity, expand: bool) -> MaterialReport:
        result = MaterialReport()
        result.entities.append(root)
        article = text_limit(page.extract.strip())
        result.materials.append(
            Material(
                SourceType.ARTICLE,
                page.title,
                f"https://ru.wikipedia.org/w/index.php?oldid={page.lastrevid}",
                article,
                {
                    "page_id": page.pageid,
                    "revision": page.lastrevid,
                    "canonical_url": page.fullurl,
                    "entity_id": root.id,
                    "format": "plain_text_extract",
                    "truncated": article != page.extract.strip(),
                    "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
                },
                "CC BY-SA 4.0",
                "Wikipedia contributors",
            )
        )
        result.paths[root.id] = ()
        result.directory[root.id] = root
        visited = {root.id}
        level = [root]
        labels = {root.id: label(root) or page.title}
        for depth, limit in enumerate((8, 4, 0) if expand else (0,)):
            if not level:
                break
            requested = (
                set().union(*(needed_labels(e.claims) for e in level)) - labels.keys()
            )
            # Properties and traversal keys have priority over incidental labels.
            ids = sorted(requested, key=lambda k: (not k.startswith("P"), k))[:240]
            result.directory.update(await self.wikidata.entities(ids))
            labels.update(
                {k: label(v) for k, v in result.directory.items() if label(v)}
            )
            links: dict[str, tuple[str, ...]] = {}
            for subject in level:
                facts, reasons = extract_facts(subject.id, subject.claims, labels)
                result.rejected.update(reasons)
                path = result.paths[subject.id]
                self._append(
                    result, root, subject, facts, labels, path[-1] if path else None
                )
                for prop in FIRST if not depth else SECOND:
                    for fact in facts:
                        if fact.property_id == prop:
                            for qid in fact.related_ids:
                                canonical = result.directory[qid].id
                                if canonical not in visited:
                                    links.setdefault(
                                        canonical, (*path, fact.statement_id)
                                    )
            level = []
            if not limit or not links:
                continue
            selected = list(links)[:limit]
            for key, entity in (
                await self.wikidata.entities(selected, claims=True)
            ).items():
                if entity.id in visited or not label(entity):
                    continue
                visited.add(entity.id)
                result.paths[entity.id] = links[key]
                result.directory[entity.id] = entity
                level.append(entity)
                result.entities.append(entity)
        return result

    def _append(
        self,
        report: MaterialReport,
        root: Entity,
        subject: Entity,
        facts: list[Fact],
        labels: dict[str, str],
        relation: str | None,
    ) -> None:
        counts = Counter(f.property_id for f in facts)
        for fact in facts:
            raw = subject.claims[fact.property_id]
            best = best_statements(raw)
            statement = next(s for s in best if s["id"] == fact.statement_id)
            content = (
                f"{labels[subject.id]} — {labels[fact.property_id]}: "
                f"{fact.value_display}"
            )
            metadata = {
                "root_entity_id": root.id,
                "subject_id": subject.id,
                "subject_label": labels[subject.id],
                "property_id": fact.property_id,
                "property_label": labels[fact.property_id],
                "statement_id": fact.statement_id,
                "rank": fact.rank,
                "datatype": fact.datatype,
                "value": fact.value,
                "value_display": fact.value_display,
                "related_entity_ids": list(fact.related_ids),
                "qualifiers": fact.qualifiers,
                "raw_qualifiers": statement.get("qualifiers", {}),
                "path": list(report.paths[subject.id]),
                "subject": names(subject),
                "targets": [names(report.directory[k]) for k in fact.related_ids],
                "group": {
                    "complete": len(best) == counts[fact.property_id]
                    and all(
                        isinstance(x, dict)
                        and x.get("rank") in ("normal", "preferred", "deprecated")
                        for x in raw
                    ),
                    "members": [
                        {
                            "id": x.get("id"),
                            "rank": x.get("rank"),
                            "value": x.get("mainsnak", {}).get("datavalue")
                            if isinstance(x.get("mainsnak"), dict)
                            else None,
                        }
                        for x in raw
                        if isinstance(x, dict)
                    ],
                },
                "references": fact.references,
                "entity_revision": subject.lastrevid,
                "relation_statement_id": relation,
            }
            if len(json.dumps(metadata, ensure_ascii=False).encode("utf-8")) > 60000:
                report.rejected["metadata_too_large"] += 1
                continue
            report.materials.append(
                Material(
                    SourceType.FACT,
                    content[:255],
                    f"https://www.wikidata.org/w/index.php?oldid={subject.lastrevid}#{fact.property_id}",
                    text_limit(content),
                    metadata,
                    "CC0",
                    "Wikidata contributors",
                )
            )
