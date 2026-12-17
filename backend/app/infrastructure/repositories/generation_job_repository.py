from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.infrastructure.db.models.catalog import GenerationJobORM


class GenerationJobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, entity: GenerationJobORM) -> GenerationJobORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_by_id(
        self, entity_id: int, *, for_update: bool = False
    ) -> GenerationJobORM | None:
        return await self._session.get(
            GenerationJobORM,
            entity_id,
            with_for_update=for_update,
            populate_existing=for_update,
        )

    async def get_by_request_id(self, request_id: str) -> GenerationJobORM | None:
        return await self._session.scalar(
            select(GenerationJobORM).where(GenerationJobORM.request_id == request_id)
        )
