from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.domain.enums import GenerationStatus, GeneratorType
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

    async def create_or_get(
        self, topic_id: int, user_id: int, request_id: str, generator: GeneratorType
    ) -> GenerationJobORM:
        stmt = insert(GenerationJobORM).values(
            topic_id=topic_id,
            user_id=user_id,
            request_id=request_id,
            generator_type=generator,
            status=GenerationStatus.PENDING,
            progress=0,
            retry_count=0,
        )
        await self._session.execute(
            stmt.on_duplicate_key_update(id=GenerationJobORM.id)
        )
        # A locking read observes the winning insert even under REPEATABLE READ.
        row = await self._session.scalar(
            select(GenerationJobORM)
            .where(GenerationJobORM.request_id == request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        assert row is not None
        return row

    async def next_pending(self) -> GenerationJobORM | None:
        return await self._session.scalar(
            select(GenerationJobORM)
            .where(GenerationJobORM.status == GenerationStatus.PENDING)
            .order_by(GenerationJobORM.created_at, GenerationJobORM.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )

    async def running(self) -> list[GenerationJobORM]:
        result = await self._session.scalars(
            select(GenerationJobORM)
            .where(GenerationJobORM.status == GenerationStatus.RUNNING)
            .order_by(GenerationJobORM.id)
            .with_for_update()
        )
        return list(result)
