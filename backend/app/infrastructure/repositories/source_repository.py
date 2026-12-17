from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.infrastructure.db.models.catalog import SourceORM


class SourceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, entity: SourceORM) -> SourceORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_by_id(self, entity_id: int) -> SourceORM | None:
        return await self._session.get(SourceORM, entity_id)

    async def list_for_topic(self, topic_id: int) -> list[SourceORM]:
        result = await self._session.scalars(
            select(SourceORM)
            .where(SourceORM.topic_id == topic_id)
            .order_by(SourceORM.fetched_at, SourceORM.id)
        )
        return list(result)
