from dataclasses import asdict

from sqlalchemy import case, func, select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.domain.enums import SourceStatus, SourceType
from backend.app.domain.models.quiz import Topic
from backend.app.infrastructure.db.models.catalog import SourceORM, TopicORM


class TopicRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, entity: TopicORM) -> TopicORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_by_id(
        self, entity_id: int, *, for_update: bool = False
    ) -> TopicORM | None:
        return await self._session.get(
            TopicORM,
            entity_id,
            with_for_update=for_update,
            populate_existing=for_update,
        )

    async def upsert(self, topic: Topic) -> TopicORM:
        values = asdict(topic)
        values.pop("id")
        values.pop("created_at")
        stmt = insert(TopicORM).values(**values)
        updates = {
            name: case(
                (
                    stmt.inserted.popularity_date >= TopicORM.popularity_date,
                    getattr(stmt.inserted, name),
                ),
                else_=getattr(TopicORM, name),
            )
            for name in values
            if name not in {"external_id", "popularity_date"}
        }
        updates["popularity_date"] = case(
            (
                stmt.inserted.popularity_date >= TopicORM.popularity_date,
                stmt.inserted.popularity_date,
            ),
            else_=TopicORM.popularity_date,
        )
        await self._session.execute(stmt.on_duplicate_key_update(list(updates.items())))
        row = await self._session.scalar(
            select(TopicORM)
            .where(TopicORM.external_id == topic.external_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        assert row is not None
        return row

    async def get_by_external_id(self, external_id: str) -> TopicORM | None:
        return await self._session.scalar(
            select(TopicORM).where(TopicORM.external_id == external_id)
        )

    async def list_popular(
        self, *, limit: int = 50, offset: int = 0, materialized_only: bool = False
    ) -> list[TopicORM]:
        stmt = select(TopicORM)
        if materialized_only:
            real = ~TopicORM.external_id.like(
                "synthetic:%"
            ) & ~TopicORM.external_id.like("offline:%")
            latest_date = (
                select(func.max(TopicORM.popularity_date)).where(real).correlate(None)
            )
            articles = (
                select(SourceORM.id)
                .where(
                    SourceORM.topic_id == TopicORM.id,
                    SourceORM.type == SourceType.ARTICLE,
                    SourceORM.status == SourceStatus.READY,
                )
                .exists()
            )
            stmt = stmt.where(
                real,
                TopicORM.popularity_date == latest_date.scalar_subquery(),
                articles,
            )
        result = await self._session.scalars(
            stmt.order_by(
                TopicORM.popularity_date.desc(), TopicORM.popularity_rank, TopicORM.id
            )
            .limit(limit)
            .offset(offset)
        )
        return list(result)

    async def list_synthetic(
        self, *, limit: int = 50, offset: int = 0, offline: bool = False
    ) -> list[TopicORM]:
        result = await self._session.scalars(
            select(TopicORM)
            .where(TopicORM.external_id.like("offline:%" if offline else "synthetic:%"))
            .order_by(TopicORM.popularity_rank, TopicORM.id)
            .limit(limit)
            .offset(offset)
        )
        return list(result)
