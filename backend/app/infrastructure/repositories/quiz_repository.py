from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.infrastructure.db.models.catalog import (
    QuestionOptionORM,
    QuestionORM,
    QuestionSourceORM,
    QuizORM,
)


class QuizRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, entity: QuizORM) -> QuizORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_by_id(
        self, entity_id: int, *, for_update: bool = False
    ) -> QuizORM | None:
        return await self._session.get(
            QuizORM, entity_id, with_for_update=for_update, populate_existing=for_update
        )

    async def list_for_topic(self, topic_id: int) -> list[QuizORM]:
        result = await self._session.scalars(
            select(QuizORM)
            .where(QuizORM.topic_id == topic_id)
            .order_by(QuizORM.variant, QuizORM.id)
        )
        return list(result)

    async def list_for_job(
        self, job_id: int, *, for_update: bool = False
    ) -> list[QuizORM]:
        stmt = (
            select(QuizORM)
            .where(QuizORM.generation_job_id == job_id)
            .order_by(QuizORM.variant)
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await self._session.scalars(stmt)
        return list(result)

    async def add_question(self, entity: QuestionORM) -> QuestionORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_question(
        self, entity_id: int, *, for_update: bool = False
    ) -> QuestionORM | None:
        return await self._session.get(
            QuestionORM,
            entity_id,
            with_for_update=for_update,
            populate_existing=for_update,
        )

    async def list_questions(self, quiz_id: int) -> list[QuestionORM]:
        result = await self._session.scalars(
            select(QuestionORM)
            .where(QuestionORM.quiz_id == quiz_id)
            .order_by(QuestionORM.position, QuestionORM.id)
        )
        return list(result)

    async def add_option(self, entity: QuestionOptionORM) -> QuestionOptionORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def list_options(self, question_id: int) -> list[QuestionOptionORM]:
        result = await self._session.scalars(
            select(QuestionOptionORM)
            .where(QuestionOptionORM.question_id == question_id)
            .order_by(QuestionOptionORM.position, QuestionOptionORM.id)
        )
        return list(result)

    async def add_source(self, entity: QuestionSourceORM) -> QuestionSourceORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def list_sources(self, question_id: int) -> list[QuestionSourceORM]:
        result = await self._session.scalars(
            select(QuestionSourceORM)
            .where(QuestionSourceORM.question_id == question_id)
            .order_by(QuestionSourceORM.source_id, QuestionSourceORM.id)
        )
        return list(result)
