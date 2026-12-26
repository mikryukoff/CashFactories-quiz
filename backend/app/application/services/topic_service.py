import asyncio
import hashlib
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

from backend.app.application.exceptions import NotFoundError
from backend.app.application.services.material_provider import WikimediaProvider
from backend.app.application.services.material_sources import (
    prepare_material_images,
    save_material_sources,
)
from backend.app.application.services.media_service import MediaService
from backend.app.application.services.real_materials import (
    checked_bundle,
    with_portraits,
)
from backend.app.application.services.source_service import (
    MaterialReport,
    SourceService,
)
from backend.app.config import get_config
from backend.app.domain.enums import SourceStatus, SourceType
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import MaterialsProvider
from backend.app.domain.models.materials import (
    classify,
    eligible_entity,
    eligible_page,
    eligible_title,
)
from backend.app.domain.models.quiz import Topic
from backend.app.domain.quiz_generation import generate_candidates
from backend.app.domain.wikimedia_evidence import targets
from backend.app.infrastructure.clients.commons import CommonsClient
from backend.app.infrastructure.clients.dto import Entity, Page, RankedPage
from backend.app.infrastructure.clients.http import (
    WikimediaError,
    WikimediaHTTP,
    collection_budget,
    safe_url,
)
from backend.app.infrastructure.clients.pageviews import PageviewsClient
from backend.app.infrastructure.clients.wikidata import WikidataClient
from backend.app.infrastructure.clients.wikipedia import WikipediaClient
from backend.app.infrastructure.db.database import get_session_factory
from backend.app.infrastructure.db.models.catalog import SourceORM, TopicORM
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from backend.app.infrastructure.files.wikimedia_archive import BUNDLE, index
from backend.app.infrastructure.files.wikimedia_media import WikimediaMediaStore
from backend.app.infrastructure.repositories.source_repository import SourceRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository
from backend.app.shared.exceptions import ApplicationError
from backend.app.shared.logging_config import get_logger

logger = get_logger(__name__)


class SourceUnavailableError(ApplicationError):
    status_code = 503
    error_code = "source_unavailable"


@dataclass(slots=True)
class Candidate:
    topic: Topic
    page: Page
    entity: Entity
    materials: MaterialReport


class TopicService:
    def __init__(
        self,
        http: WikimediaHTTP,
        provider: MaterialsProvider | None = None,
        *,
        real: WikimediaProvider | None = None,
    ) -> None:
        self.ranking = PageviewsClient(http)
        self.wikipedia = WikipediaClient(http)
        self.wikidata = WikidataClient(http)
        self.sources = SourceService(self.wikidata)
        self.media = MediaService(
            CommonsClient(http),
            WikimediaMediaStore(http, Path(get_config().user_data.base_path) / "media"),
        )
        self._refresh_lock = asyncio.Lock()
        self.provider = provider or FixtureProvider()
        self.real = real or WikimediaProvider(
            Path(get_config().user_data.base_path) / "media"
        )

    async def list_topics(
        self,
        limit: int,
        offset: int,
        source: Literal["wikimedia", "synthetic", "offline"] = "wikimedia",
    ) -> list[TopicORM]:
        async with get_session_factory()() as session:
            repo = TopicRepository(session)
            if source in ("synthetic", "offline"):
                return await repo.list_synthetic(
                    limit=limit, offset=offset, offline=source == "offline"
                )
            return await repo.list_popular(
                limit=limit, offset=offset, materialized_only=True
            )

    async def get_topic(self, topic_id: int) -> TopicORM:
        async with get_session_factory()() as session:
            topic = await TopicRepository(session).get_by_id(topic_id)
            if topic is None:
                raise NotFoundError("Topic not found")
            return topic

    async def list_sources(self, topic_id: int) -> list[SourceORM]:
        async with get_session_factory()() as session:
            if await TopicRepository(session).get_by_id(topic_id) is None:
                raise NotFoundError("Topic not found")
            return await SourceRepository(session).list_for_topic(topic_id)

    async def candidate(self, entry: RankedPage, day: date) -> Candidate | None:
        with collection_budget():
            return await self._candidate(entry, day)

    async def _candidate(self, entry: RankedPage, day: date) -> Candidate | None:
        page = await self.wikipedia.page(entry.article.replace("_", " "))
        if page is None or not eligible_page(
            page.title, page.ns, page.extract, page.pageprops
        ):
            return None
        entity = (
            await self.wikidata.entities([page.pageprops["wikibase_item"]], claims=True)
        ).get(page.pageprops["wikibase_item"])
        if entity is None or not eligible_entity(entity.claims):
            return None
        manifest = await asyncio.to_thread(index, self.real.archive)
        reviewed = manifest["portraits"]
        # Without a reviewed portrait even a large text corpus cannot be played.
        linked = {entity.id}
        for prop in ("P22", "P25", "P26", "P40"):
            linked.update(targets(entity.claims, prop))
        expand = bool(
            linked.intersection(reviewed) and "Q5" in targets(entity.claims, "P31")
        )
        materials = await self.sources.collect(page, entity, expand=expand)
        facts, properties = materials.fact_counts()
        if facts < 5 or properties < 3:
            return None
        safe_url(page.fullurl, {"ru.wikipedia.org"})
        topic = Topic(
            external_id=f"wiki:ru:{page.pageid}",
            title=page.title[:255],
            description=page.extract.strip()[:600],
            category=classify(entity.claims),
            source_url=page.fullurl,
            image_url=None,
            popularity_value=entry.views,
            popularity_rank=entry.rank,
            popularity_date=day,
            fetched_at=datetime.now(UTC).replace(tzinfo=None),
        )
        article = materials.materials[0]
        if expand:
            bundle = await checked_bundle(
                page, materials, self.wikipedia, offline=False
            )
            await self.media.add_images(materials, entity.id, portraits=set(reviewed))
            bundle = with_portraits(bundle, materials, reviewed)
            bundle = replace(
                bundle,
                images=tuple(
                    replace(i, resource="live/" + i.resource) for i in bundle.images
                ),
            )
            topic = replace(topic, category=bundle.topic.category)
            snapshot = (await asyncio.to_thread(normalize_materials, bundle)).snapshot
            candidates = await asyncio.to_thread(generate_candidates, snapshot)
            raw = BUNDLE.dump_json(bundle)
            article.metadata.update(
                snapshot=raw.decode(),
                snapshot_hash=hashlib.sha256(raw).hexdigest(),
                candidate_count=len(candidates),
            )
            # Store the audit inputs once. Normalized evidence gets its own
            # immutable rows and question links during atomic generation.
            materials.materials = [
                m
                for m in materials.materials
                if m.type != SourceType.FACT
                or m.metadata["statement_id"] in {f.id for f in bundle.facts}
            ]
        else:
            await self.media.add_images(materials, entity.id)
            article.metadata["candidate_count"] = 0
        return Candidate(topic, page, entity, materials)

    async def _refresh_local(self, limit: int, offline: bool) -> list[TopicORM]:
        """Register the offline inputs explicitly for the same generation API."""
        prepared = []
        provider = self.real if offline else self.provider
        topics = await provider.list_topics()
        for rank, material_topic in enumerate(topics[:limit], 1):
            bundle = await provider.load(material_topic.id)
            if bundle.origin.kind != ("real" if offline else "synthetic"):
                raise SourceUnavailableError("Local materials are unavailable")
            snapshot = (await asyncio.to_thread(normalize_materials, bundle)).snapshot
            images = tuple(item.source for item in snapshot.images)
            media = {image.id: await provider.read_image(image) for image in images}
            metadata = await prepare_material_images(
                Path(get_config().user_data.base_path) / "media", images, media
            )
            now = datetime.now(UTC).replace(tzinfo=None)
            topic = Topic(
                external_id=bundle.topic.id,
                title=bundle.topic.title,
                description=bundle.topic.description,
                category=bundle.topic.category,
                source_url=(
                    f"https://ru.wikipedia.org/?curid={bundle.topic.id.split(':')[-1]}"
                    if offline
                    else bundle.topic.id
                ),
                image_url=None,
                popularity_value=0,
                popularity_rank=rank,
                popularity_date=now.date(),
                fetched_at=now,
            )
            used = (
                {key for fact in snapshot.facts for key in fact.evidence_ids}
                | {key for entity in snapshot.entities for key in entity.evidence_ids}
                | set(metadata)
            )
            prepared.append((topic, snapshot, used, metadata))
        async with get_session_factory().begin() as session:
            repo = TopicRepository(session)
            result = []
            for input_topic, snapshot, used, metadata in prepared:
                topic_row = await repo.upsert(input_topic)
                await save_material_sources(
                    session, topic_row.id, snapshot, used, metadata
                )
                result.append(topic_row)
            return result

    async def refresh(
        self,
        limit: int = 6,
        source: Literal["wikimedia", "synthetic", "offline"] = "wikimedia",
        *,
        rank: int | None = None,
    ) -> list[TopicORM]:
        if source in ("synthetic", "offline"):
            return await self._refresh_local(limit, source == "offline")
        async with self._refresh_lock:
            try:
                day, ranking = await self.ranking.latest(datetime.now(UTC).date())
                candidates: dict[str, Candidate] = {}
                entries = [
                    e
                    for e in ranking.articles
                    if eligible_title(e.article) and (rank is None or rank == e.rank)
                ][:36]
                for start in range(0, len(entries), 4):
                    batch = await asyncio.gather(
                        *(self.candidate(e, day) for e in entries[start : start + 4])
                    )
                    for item in batch:
                        if item is not None:
                            candidates.setdefault(item.topic.external_id, item)
                        if len(candidates) >= limit:
                            break
                    if len(candidates) >= limit:
                        break
                if not candidates:
                    raise SourceUnavailableError("No suitable popular topics found")
                for item in candidates.values():
                    item.materials.materials[0].metadata["assessment"] = {
                        **item.materials.assessment(),
                        "generation_5x5": "requires validation"
                        if int(
                            str(
                                item.materials.materials[0].metadata.get(
                                    "candidate_count", 0
                                )
                            )
                        )
                        >= 25
                        else "insufficient materials",
                    }
                    image = next(
                        (
                            m
                            for m in item.materials.materials
                            if m.type == SourceType.IMAGE
                            and m.metadata["entity_id"] == item.entity.id
                        ),
                        None,
                    )
                    item.topic = replace(
                        item.topic,
                        image_url=f"/media/{image.media_path}" if image else None,
                    )
            except WikimediaError as exc:
                logger.warning("Wikimedia refresh failed: {}", str(exc))
                raise SourceUnavailableError(str(exc)) from exc
            async with get_session_factory().begin() as session:
                repo = TopicRepository(session)
                result = []
                for item in candidates.values():
                    topic = await repo.upsert(item.topic)
                    await SourceRepository(session).add_versions(
                        topic.id,
                        [
                            SourceORM(
                                topic_id=topic.id,
                                type=m.type,
                                title=m.title,
                                url=m.url,
                                content=m.content,
                                source_metadata=m.metadata,
                                license=m.license,
                                author=m.author,
                                media_path=m.media_path,
                                status=SourceStatus.READY,
                                fetched_at=item.topic.fetched_at,
                            )
                            for m in item.materials.materials
                        ],
                    )
                    result.append(topic)
                return result
