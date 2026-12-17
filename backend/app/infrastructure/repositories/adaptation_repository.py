from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.infrastructure.db.models.gameplay import (
    AdaptationEventORM,
    AdaptationProfileORM,
)


class AdaptationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_profile(self, entity: AdaptationProfileORM) -> AdaptationProfileORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_profile(
        self, user_id: int, topic_id: int, *, for_update: bool = False
    ) -> AdaptationProfileORM | None:
        stmt = select(AdaptationProfileORM).where(
            AdaptationProfileORM.user_id == user_id,
            AdaptationProfileORM.topic_id == topic_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(stmt)

    async def add_event(self, entity: AdaptationEventORM) -> AdaptationEventORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def list_events(self, profile_id: int) -> list[AdaptationEventORM]:
        result = await self._session.scalars(
            select(AdaptationEventORM)
            .where(AdaptationEventORM.profile_id == profile_id)
            .order_by(AdaptationEventORM.created_at, AdaptationEventORM.id)
        )
        return list(result)
