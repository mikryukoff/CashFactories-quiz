from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.infrastructure.db.models.catalog import TopicORM


class TopicRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, entity: TopicORM) -> TopicORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_by_id(self, entity_id: int) -> TopicORM | None:
        return await self._session.get(TopicORM, entity_id)

    async def get_by_external_id(self, external_id: str) -> TopicORM | None:
        return await self._session.scalar(
            select(TopicORM).where(TopicORM.external_id == external_id)
        )

    async def list_popular(self, *, limit: int = 50, offset: int = 0) -> list[TopicORM]:
        result = await self._session.scalars(
            select(TopicORM)
            .order_by(
                TopicORM.popularity_date.desc(), TopicORM.popularity_rank, TopicORM.id
            )
            .limit(limit)
            .offset(offset)
        )
        return list(result)
