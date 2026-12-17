import json
from collections import Counter
from dataclasses import dataclass, field

from backend.app.domain.enums import SourceType
from backend.app.domain.models.facts import Fact, extract_facts, needed_labels
from backend.app.infrastructure.clients.dto import Entity, Page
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


class SourceService:
    def __init__(self, wikidata: WikidataClient) -> None:
        self.wikidata = wikidata

    async def collect(self, page: Page, root: Entity) -> MaterialReport:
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
        labels = {root.id: label(root) or page.title}
        requested = sorted(needed_labels(root.claims))[:180]
        labels.update(
            {
                k: label(v)
                for k, v in (await self.wikidata.entities(requested)).items()
                if label(v)
            }
        )
        root_facts, reasons = extract_facts(root.id, root.claims, labels)
        result.rejected.update(reasons)
        self._append(result, root, root, root_facts, labels, None)
        # Follow at most two linked entities and retain their originating relation.
        links: dict[str, Fact] = {}
        for fact in root_facts:
            if fact.property_id in {
                "P57",
                "P50",
                "P19",
                "P36",
                "P170",
                "P171",
                "P131",
                "P178",
                "P17",
                "P276",
            }:
                for item in fact.related_ids:
                    if item != root.id:
                        links.setdefault(item, fact)
        related = await self.wikidata.entities(list(links)[:2], claims=True)
        requested = sorted(
            set().union(*(needed_labels(e.claims) for e in related.values()))
            - labels.keys()
        )[:180]
        labels.update(
            {
                k: label(v)
                for k, v in (await self.wikidata.entities(requested)).items()
                if label(v)
            }
        )
        for item, entity in related.items():
            result.entities.append(entity)
            labels[item] = label(entity) or labels.get(item, item)
            facts, reasons = extract_facts(item, entity.claims, labels)
            result.rejected.update(reasons)
            self._append(result, root, entity, facts, labels, links[item].statement_id)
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
        for fact in facts:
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
                "qualifiers": {},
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
                    f"https://www.wikidata.org/wiki/{subject.id}#{fact.property_id}",
                    text_limit(content),
                    metadata,
                    "CC0",
                    "Wikidata contributors",
                )
            )
