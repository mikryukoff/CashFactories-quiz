import asyncio
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path

from backend.app.application.exceptions import NotFoundError
from backend.app.application.services.media_service import MediaService
from backend.app.application.services.source_service import (
    MaterialReport,
    SourceService,
)
from backend.app.config import get_config
from backend.app.domain.enums import SourceStatus, SourceType
from backend.app.domain.models.materials import (
    classify,
    eligible_entity,
    eligible_page,
    eligible_title,
)
from backend.app.domain.models.quiz import Topic
from backend.app.infrastructure.clients.commons import CommonsClient
from backend.app.infrastructure.clients.dto import Entity, Page, RankedPage
from backend.app.infrastructure.clients.http import (
    WikimediaError,
    WikimediaHTTP,
    safe_url,
)
from backend.app.infrastructure.clients.pageviews import PageviewsClient
from backend.app.infrastructure.clients.wikidata import WikidataClient
from backend.app.infrastructure.clients.wikipedia import WikipediaClient
from backend.app.infrastructure.db.database import get_session_factory
from backend.app.infrastructure.db.models.catalog import SourceORM, TopicORM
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
    def __init__(self, http: WikimediaHTTP) -> None:
        self.ranking = PageviewsClient(http)
        self.wikipedia = WikipediaClient(http)
        self.wikidata = WikidataClient(http)
        self.sources = SourceService(self.wikidata)
        self.media = MediaService(
            CommonsClient(http),
            WikimediaMediaStore(http, Path(get_config().user_data.base_path) / "media"),
        )
        self._refresh_lock = asyncio.Lock()

    async def list_topics(self, limit: int, offset: int) -> list[TopicORM]:
        async with get_session_factory()() as session:
            return await TopicRepository(session).list_popular(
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
        materials = await self.sources.collect(page, entity)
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
        return Candidate(topic, page, entity, materials)

    async def refresh(self, limit: int = 6) -> list[TopicORM]:
        async with self._refresh_lock:
            try:
                day, ranking = await self.ranking.latest(datetime.now(UTC).date())
                candidates: dict[str, Candidate] = {}
                entries = [e for e in ranking.articles if eligible_title(e.article)][
                    :36
                ]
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
                    await self.media.add_images(item.materials, item.entity.id)
                    item.materials.materials[0].metadata["assessment"] = (
                        item.materials.assessment()
                    )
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
