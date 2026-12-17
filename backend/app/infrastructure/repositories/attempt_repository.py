from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.infrastructure.db.models.gameplay import (
    AttemptORM,
    AttemptQuestionORM,
)


class AttemptRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, entity: AttemptORM) -> AttemptORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_by_id(
        self, entity_id: int, *, for_update: bool = False
    ) -> AttemptORM | None:
        return await self._session.get(
            AttemptORM,
            entity_id,
            with_for_update=for_update,
            populate_existing=for_update,
        )

    async def add_question(self, entity: AttemptQuestionORM) -> AttemptQuestionORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_question(
        self, entity_id: int, *, for_update: bool = False
    ) -> AttemptQuestionORM | None:
        return await self._session.get(
            AttemptQuestionORM,
            entity_id,
            with_for_update=for_update,
            populate_existing=for_update,
        )

    async def list_questions(self, attempt_id: int) -> list[AttemptQuestionORM]:
        result = await self._session.scalars(
            select(AttemptQuestionORM)
            .where(AttemptQuestionORM.attempt_id == attempt_id)
            .order_by(AttemptQuestionORM.id)
        )
        return list(result)
