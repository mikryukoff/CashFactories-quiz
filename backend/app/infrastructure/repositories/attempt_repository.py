from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.domain.enums import AttemptStatus
from backend.app.infrastructure.db.models.catalog import QuizORM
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

    async def create_or_get(
        self, quiz: QuizORM, user_id: int, request_id: str, preview: bool
    ) -> tuple[AttemptORM, bool]:
        entity = AttemptORM(
            quiz_id=quiz.id,
            user_id=user_id,
            request_id=request_id,
            preview=preview,
            quiz_title=quiz.title,
            quiz_revision=quiz.revision,
            topic_id=quiz.topic_id,
            started_at=datetime.now(UTC).replace(tzinfo=None, microsecond=0),
        )
        # A savepoint distinguishes a new attempt from a replay without a
        # locking read of an empty range of attempt_questions.
        try:
            async with self._session.begin_nested():
                await self.add(entity)
            return entity, True
        except IntegrityError as exc:
            if getattr(exc.orig, "args", (None,))[0] != 1062:
                raise
        row = await self._session.scalar(
            select(AttemptORM)
            .where(AttemptORM.user_id == user_id, AttemptORM.request_id == request_id)
            # Duplicate inserts may hold shared locks on the unique key.
            # A replay needs a current read, with no exclusive lock upgrade.
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        assert row is not None
        return row, False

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

    async def list_questions(
        self, attempt_id: int, *, for_update: bool = False
    ) -> list[AttemptQuestionORM]:
        stmt = (
            select(AttemptQuestionORM)
            .where(AttemptQuestionORM.attempt_id == attempt_id)
            .order_by(AttemptQuestionORM.id)
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await self._session.scalars(stmt)
        return list(result)

    async def flush(self) -> None:
        await self._session.flush()

    async def history(
        self,
        user_id: int,
        *,
        quiz_id: int | None,
        topic_id: int | None,
        status: AttemptStatus | None,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[AttemptORM, int]], int]:
        predicates = [
            AttemptORM.user_id == user_id,
            AttemptORM.preview.is_(False),
            AttemptORM.request_id.is_not(None),
        ]
        if quiz_id is not None:
            predicates.append(AttemptORM.quiz_id == quiz_id)
        if topic_id is not None:
            predicates.append(AttemptORM.topic_id == topic_id)
        if status is not None:
            predicates.append(AttemptORM.status == status)
        total = await self._session.scalar(
            select(func.count()).select_from(AttemptORM).where(*predicates)
        )
        # The indexed correlated aggregate only reads answer rows for each
        # selected attempt. Both filtering and pagination happen in MySQL.
        answered = (
            select(func.count(AttemptQuestionORM.id))
            .where(
                AttemptQuestionORM.attempt_id == AttemptORM.id,
                AttemptQuestionORM.answered_at.is_not(None),
            )
            .correlate(AttemptORM)
            .scalar_subquery()
        )
        rows = await self._session.execute(
            select(AttemptORM, answered)
            .where(*predicates)
            .order_by(AttemptORM.started_at.desc(), AttemptORM.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return [(row, count) for row, count in rows], total or 0
