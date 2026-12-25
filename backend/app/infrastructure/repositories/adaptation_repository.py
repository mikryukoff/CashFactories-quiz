from sqlalchemy import func, select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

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

    async def lock_or_create(self, user_id: int, topic_id: int) -> AdaptationProfileORM:
        # Let the unique index serialize competing first answers. A locking
        # read sees the winner even if authentication opened an older snapshot.
        stmt = insert(AdaptationProfileORM).values(user_id=user_id, topic_id=topic_id)
        await self._session.execute(
            stmt.on_duplicate_key_update(id=AdaptationProfileORM.id)
        )
        profile = await self.get_profile(user_id, topic_id, for_update=True)
        assert profile is not None
        return profile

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

    async def save_transition(
        self, profile: AdaptationProfileORM, event: AdaptationEventORM
    ) -> AdaptationEventORM:
        # Even two writes in the same second must use the event timestamp.
        # Otherwise onupdate supplies microseconds and MySQL rounds DATETIME.
        profile.updated_at = event.created_at
        flag_modified(profile, "updated_at")
        return await self.add_event(event)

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

    async def event_page(
        self, profile_id: int, limit: int, offset: int
    ) -> tuple[list[AdaptationEventORM], int]:
        event = AdaptationEventORM
        condition = event.profile_id == profile_id
        total = await self._session.scalar(
            select(func.count(event.id)).where(condition)
        )
        rows = await self._session.scalars(
            select(event)
            .where(condition)
            .order_by(event.created_at.desc(), event.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(rows), total or 0

    async def answer_events(
        self, question_ids: list[int], *, replay: bool = False
    ) -> dict[int, AdaptationEventORM]:
        stmt = select(AdaptationEventORM).where(
            AdaptationEventORM.attempt_question_id.in_(question_ids)
        )
        if replay:
            # Authentication may have opened a snapshot before the first answer
            # committed. Match the current read of the locked attempt.
            stmt = stmt.with_for_update(read=True)
        rows = await self._session.scalars(stmt)
        return {
            e.attempt_question_id: e for e in rows if e.attempt_question_id is not None
        }
