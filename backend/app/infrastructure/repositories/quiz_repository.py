from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.domain.enums import QuizStatus
from backend.app.domain.models.quiz import QuestionOption, QuestionSource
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

    async def list_for_topic(
        self, topic_id: int, *, ready_only: bool = False
    ) -> list[QuizORM]:
        stmt = (
            select(QuizORM)
            .where(QuizORM.topic_id == topic_id)
            .order_by(QuizORM.variant, QuizORM.id)
        )
        if ready_only:
            stmt = stmt.where(QuizORM.status == QuizStatus.READY)
        result = await self._session.scalars(stmt)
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

    async def list_questions(
        self, quiz_id: int, *, for_update: bool = False
    ) -> list[QuestionORM]:
        stmt = (
            select(QuestionORM)
            .where(QuestionORM.quiz_id == quiz_id)
            .order_by(QuestionORM.position, QuestionORM.id)
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await self._session.scalars(stmt)
        return list(result)

    async def add_option(self, entity: QuestionOptionORM) -> QuestionOptionORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def list_options(
        self, question_id: int, *, for_update: bool = False
    ) -> list[QuestionOptionORM]:
        stmt = (
            select(QuestionOptionORM)
            .where(QuestionOptionORM.question_id == question_id)
            .order_by(QuestionOptionORM.position, QuestionOptionORM.id)
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await self._session.scalars(stmt)
        return list(result)

    async def list_quiz_options(
        self, question_ids: list[int], *, for_update: bool = False
    ) -> list[QuestionOptionORM]:
        stmt = (
            select(QuestionOptionORM)
            .where(QuestionOptionORM.question_id.in_(question_ids))
            .order_by(QuestionOptionORM.question_id, QuestionOptionORM.position)
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list(await self._session.scalars(stmt))

    async def replace_options(
        self, question_id: int, options: tuple[QuestionOption, ...]
    ) -> None:
        await self._session.execute(
            delete(QuestionOptionORM).where(
                QuestionOptionORM.question_id == question_id
            )
        )
        self._session.add_all(
            [
                QuestionOptionORM(
                    question_id=question_id,
                    position=option.position,
                    text=option.text,
                    is_correct=option.is_correct,
                )
                for option in options
            ]
        )
        await self._session.flush()

    async def add_source(self, entity: QuestionSourceORM) -> QuestionSourceORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def list_sources(
        self, question_id: int, *, for_update: bool = False
    ) -> list[QuestionSourceORM]:
        stmt = (
            select(QuestionSourceORM)
            .where(QuestionSourceORM.question_id == question_id)
            .order_by(QuestionSourceORM.source_id, QuestionSourceORM.id)
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await self._session.scalars(stmt)
        return list(result)

    async def list_quiz_sources(
        self, question_ids: list[int], *, for_update: bool = False
    ) -> list[QuestionSourceORM]:
        stmt = (
            select(QuestionSourceORM)
            .where(QuestionSourceORM.question_id.in_(question_ids))
            .order_by(QuestionSourceORM.question_id, QuestionSourceORM.source_id)
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list(await self._session.scalars(stmt))

    async def replace_sources(
        self, question_id: int, sources: tuple[QuestionSource, ...]
    ) -> None:
        await self._session.execute(
            delete(QuestionSourceORM).where(
                QuestionSourceORM.question_id == question_id
            )
        )
        self._session.add_all(
            [
                QuestionSourceORM(
                    question_id=question_id,
                    source_id=source.source_id,
                    evidence=source.evidence,
                )
                for source in sources
            ]
        )
        await self._session.flush()

    async def flush(self) -> None:
        await self._session.flush()

    async def refresh(self, entity: QuizORM | QuestionORM) -> None:
        await self._session.refresh(entity)
