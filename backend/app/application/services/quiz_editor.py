"""Read and edit quiz aggregates through the Common unit of work."""

from dataclasses import dataclass
from pathlib import Path

from backend.app.application.exceptions import (
    NotFoundError,
    QuizNotReadyError,
    QuizValidationError,
    RevisionConflictError,
)
from backend.app.application.security.audit_service import AuditService
from backend.app.domain.enums import (
    Difficulty,
    QuestionType,
    QuizStatus,
    SourceStatus,
    SourceType,
)
from backend.app.domain.models.quiz import Question, QuestionOption, QuestionSource
from backend.app.domain.models.user import UserRole
from backend.app.domain.quiz_editor import (
    validate_question_content,
    validate_quiz_composition,
)
from backend.app.domain.quiz_generation import QUESTIONS_PER_QUIZ
from backend.app.infrastructure.clients.http import WikimediaError
from backend.app.infrastructure.db.models.catalog import (
    QuestionOptionORM,
    QuestionORM,
    QuestionSourceORM,
    QuizORM,
    SourceORM,
)
from backend.app.infrastructure.files.stored_media import verify_stored_image
from backend.app.infrastructure.repositories.quiz_repository import QuizRepository
from backend.app.infrastructure.repositories.source_repository import SourceRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository


@dataclass(frozen=True, slots=True)
class EvidenceDetails:
    link: QuestionSourceORM
    source: SourceORM


@dataclass(frozen=True, slots=True)
class QuestionDetails:
    question: QuestionORM
    options: tuple[QuestionOptionORM, ...]
    sources: tuple[EvidenceDetails, ...]
    image_source: SourceORM | None


@dataclass(frozen=True, slots=True)
class QuizDetails:
    quiz: QuizORM
    questions: tuple[QuestionDetails, ...]


@dataclass(frozen=True, slots=True)
class QuestionChanges:
    expected_revision: int
    text: str | None = None
    explanation: str | None = None
    type: QuestionType | None = None
    difficulty: Difficulty | None = None
    replace_image: bool = False
    image_source_id: int | None = None
    options: tuple[QuestionOption, ...] | None = None
    sources: tuple[QuestionSource, ...] | None = None


class QuizEditorService:
    def __init__(
        self,
        quizzes: QuizRepository,
        topics: TopicRepository,
        sources: SourceRepository,
        media_root: Path,
        audit: AuditService,
    ) -> None:
        self.quizzes = quizzes
        self.topics = topics
        self.sources = sources
        self.media_root = media_root
        self.audit = audit

    async def list_quizzes(self, topic_id: int, role: UserRole) -> list[QuizORM]:
        if await self.topics.get_by_id(topic_id) is None:
            raise NotFoundError("Topic not found")
        return await self.quizzes.list_for_topic(
            topic_id, ready_only=role != UserRole.ADMIN
        )

    async def get_quiz(self, quiz_id: int, role: UserRole) -> QuizDetails | QuizORM:
        quiz = await self.quizzes.get_by_id(quiz_id)
        if quiz is None or (role != UserRole.ADMIN and quiz.status != QuizStatus.READY):
            raise NotFoundError("Quiz not found")
        if role != UserRole.ADMIN:
            return quiz
        return await self._quiz_details(quiz)

    async def _quiz_details(
        self, quiz: QuizORM, *, for_update: bool = False
    ) -> QuizDetails:
        questions = await self.quizzes.list_questions(quiz.id, for_update=for_update)
        ids = [q.id for q in questions]
        options = await self.quizzes.list_quiz_options(ids, for_update=for_update)
        links = await self.quizzes.list_quiz_sources(ids, for_update=for_update)
        source_ids = {link.source_id for link in links} | {
            q.image_source_id for q in questions if q.image_source_id is not None
        }
        sources = await self.sources.get_many(source_ids, for_update=for_update)
        if any(link.source_id not in sources for link in links):
            raise NotFoundError("Question source not found")
        return QuizDetails(
            quiz,
            tuple(
                QuestionDetails(
                    question,
                    tuple(o for o in options if o.question_id == question.id),
                    tuple(
                        EvidenceDetails(link, sources[link.source_id])
                        for link in links
                        if link.question_id == question.id
                    ),
                    sources.get(question.image_source_id or 0),
                )
                for question in questions
            ),
        )

    async def _question_details(
        self, question: QuestionORM, *, for_update: bool = False
    ) -> QuestionDetails:
        options = await self.quizzes.list_options(question.id, for_update=for_update)
        links = await self.quizzes.list_sources(question.id, for_update=for_update)
        evidence = []
        for link in links:
            source = await self.sources.get_by_id(link.source_id)
            if source is None:
                raise NotFoundError("Question source not found")
            evidence.append(EvidenceDetails(link, source))
        image = (
            await self.sources.get_by_id(question.image_source_id)
            if question.image_source_id is not None
            else None
        )
        return QuestionDetails(question, tuple(options), tuple(evidence), image)

    async def _lock_quiz(
        self, quiz_id: int, expected_revision: int | None = None
    ) -> QuizORM:
        quiz = await self.quizzes.get_by_id(quiz_id, for_update=True)
        if quiz is None:
            raise NotFoundError("Quiz not found")
        if expected_revision is not None and quiz.revision != expected_revision:
            raise RevisionConflictError(quiz.id, expected_revision, quiz.revision)
        return quiz

    async def _lock_question(
        self, question_id: int, expected_revision: int
    ) -> tuple[QuizORM, QuestionORM]:
        existing = await self.quizzes.get_question(question_id)
        if existing is None:
            raise NotFoundError("Question not found")
        # Lock parent first in every editor operation, including publication.
        quiz = await self._lock_quiz(existing.quiz_id)
        question = await self.quizzes.get_question(question_id, for_update=True)
        if question is None or question.quiz_id != quiz.id:
            raise NotFoundError("Question not found")
        if question.revision != expected_revision:
            raise RevisionConflictError(
                question.id, expected_revision, question.revision
            )
        return quiz, question

    async def patch_quiz(
        self,
        quiz_id: int,
        expected_revision: int,
        *,
        title: str | None,
        description: str | None,
        actor_id: int,
    ) -> QuizDetails:
        quiz = await self._lock_quiz(quiz_id, expected_revision)
        changes = {
            field: value
            for field, value in (("title", title), ("description", description))
            if value is not None and getattr(quiz, field) != value
        }
        if changes:
            previous_status = quiz.status
            for field, value in changes.items():
                setattr(quiz, field, value)
            quiz.revision += 1
            quiz.status = QuizStatus.DRAFT
            await self.quizzes.flush()
            await self.quizzes.refresh(quiz)
            await self.audit.log(
                user_id=actor_id,
                action="quiz_updated",
                details={
                    "quiz_id": quiz.id,
                    "previous_revision": expected_revision,
                    "revision": quiz.revision,
                    "fields": sorted(changes),
                    "previous_status": previous_status.value,
                    "status": quiz.status.value,
                },
            )
        return await self._quiz_details(quiz, for_update=True)

    def _content(
        self, details: QuestionDetails, changes: QuestionChanges
    ) -> tuple[Question, tuple[QuestionOption, ...], tuple[QuestionSource, ...]]:
        row = details.question
        try:
            question = Question(
                id=row.id,
                quiz_id=row.quiz_id,
                text=changes.text if changes.text is not None else row.text,
                explanation=changes.explanation
                if changes.explanation is not None
                else row.explanation,
                type=changes.type if changes.type is not None else row.type,
                difficulty=changes.difficulty
                if changes.difficulty is not None
                else Difficulty(row.difficulty),
                image_source_id=changes.image_source_id
                if changes.replace_image
                else row.image_source_id,
                position=row.position,
                revision=row.revision,
                is_reviewed=row.is_reviewed,
            )
            options = (
                changes.options
                if changes.options is not None
                else tuple(
                    QuestionOption(
                        question_id=row.id,
                        text=o.text,
                        position=o.position,
                        is_correct=o.is_correct,
                    )
                    for o in details.options
                )
            )
            sources = (
                changes.sources
                if changes.sources is not None
                else tuple(
                    QuestionSource(
                        question_id=row.id,
                        source_id=e.link.source_id,
                        evidence=e.link.evidence,
                    )
                    for e in details.sources
                )
            )
            validate_question_content(question, options, sources)
        except ValueError as exc:
            raise QuizValidationError(
                str(exc), details={"question_id": row.id}
            ) from exc
        return question, options, sources

    async def _validate_sources(
        self,
        topic_id: int,
        question: Question,
        sources: tuple[QuestionSource, ...],
        *,
        resolved_sources: dict[int, SourceORM] | None = None,
    ) -> str | None:
        resolved: dict[int, SourceORM] = {}
        for link in sources:
            source = (
                resolved_sources.get(link.source_id)
                if resolved_sources is not None
                else await self.sources.get_by_id(link.source_id)
            )
            if (
                source is None
                or source.topic_id != topic_id
                or source.status != SourceStatus.READY
                or not source.url.strip()
                or (
                    source.type != SourceType.IMAGE
                    and not (source.content or "").strip()
                )
            ):
                raise QuizValidationError(
                    "Source is unavailable or belongs to another topic",
                    details={"question_id": question.id, "source_id": link.source_id},
                )
            resolved[link.source_id] = source
        if question.type == QuestionType.MULTIPLE_CHOICE:
            if not any(
                source.type in (SourceType.ARTICLE, SourceType.FACT)
                for source in resolved.values()
            ):
                raise QuizValidationError(
                    "Text question needs a fact or article source",
                    details={"question_id": question.id},
                )
            return None
        image = resolved.get(question.image_source_id or 0)
        if (
            image is None
            or image.type != SourceType.IMAGE
            or not image.media_path
            or not (image.license or "").strip()
            or not (image.author or "").strip()
        ):
            raise QuizValidationError(
                "Verified, attributed image is required",
                details={"question_id": question.id},
            )
        try:
            await verify_stored_image(
                self.media_root, image.media_path, image.source_metadata
            )
        except WikimediaError as exc:
            raise QuizValidationError(
                str(exc), details={"question_id": question.id, "source_id": image.id}
            ) from exc
        return image.media_path.split(".", 1)[0]

    async def playable_details(self, quiz: QuizORM, *, preview: bool) -> QuizDetails:
        """Validate a locked aggregate using the same rules as publication."""
        details = await self._quiz_details(quiz, for_update=True)
        await self._validate_quiz(details, require_review=not preview)
        return details

    async def _validate_quiz(
        self, details: QuizDetails, *, require_review: bool = True
    ) -> None:
        quiz = details.quiz
        if not quiz.title.strip() or len(details.questions) != QUESTIONS_PER_QUIZ:
            raise QuizValidationError(
                "Quiz requires a title and five questions", details={"quiz_id": quiz.id}
            )
        unreviewed = [
            q.question.id for q in details.questions if not q.question.is_reviewed
        ]
        if require_review and unreviewed:
            raise QuizNotReadyError(
                "Review all questions before publishing",
                details={"quiz_id": quiz.id, "unreviewed_question_ids": unreviewed},
            )
        checked = []
        for item in details.questions:
            # Publication and start share this gate. Attribution links can
            # identify the subject before the player answers.
            if item.image_source and item.image_source.license not in {
                "CC0",
                "CC0 1.0",
                "Public domain",
            }:
                raise QuizValidationError("Image requires attribution during display")
            question, _, sources = self._content(
                item, QuestionChanges(item.question.revision)
            )
            image_digest = await self._validate_sources(
                quiz.topic_id,
                question,
                sources,
                resolved_sources={e.source.id: e.source for e in item.sources},
            )
            checked.append((question, image_digest))
        try:
            validate_quiz_composition(
                quiz.id, tuple(checked), require_review=require_review
            )
        except ValueError as exc:
            raise QuizValidationError(str(exc), details={"quiz_id": quiz.id}) from exc

    async def patch_question(
        self, question_id: int, changes: QuestionChanges, *, actor_id: int
    ) -> QuestionDetails:
        quiz, row = await self._lock_question(question_id, changes.expected_revision)
        details = await self._question_details(row, for_update=True)
        question, options, sources = self._content(details, changes)
        await self._validate_sources(quiz.topic_id, question, sources)
        fields = {
            field: getattr(question, field)
            for field in (
                "text",
                "explanation",
                "type",
                "difficulty",
                "image_source_id",
            )
            if getattr(row, field) != getattr(question, field)
        }
        options_changed = sorted(
            (o.position, o.text, o.is_correct) for o in options
        ) != [(o.position, o.text, o.is_correct) for o in details.options]
        sources_changed = sorted((s.source_id, s.evidence) for s in sources) != [
            (s.link.source_id, s.link.evidence) for s in details.sources
        ]
        if not fields and not options_changed and not sources_changed:
            return details
        previous_status = quiz.status
        for field, value in fields.items():
            setattr(row, field, value)
        if options_changed:
            await self.quizzes.replace_options(row.id, options)
        if sources_changed:
            await self.quizzes.replace_sources(row.id, sources)
        row.revision += 1
        row.is_reviewed = False
        quiz.status = QuizStatus.DRAFT
        quiz.revision += 1
        await self.quizzes.flush()
        await self.quizzes.refresh(row)
        changed_fields = list(fields)
        if options_changed:
            changed_fields.append("options")
        if sources_changed:
            changed_fields.append("sources")
        await self.audit.log(
            user_id=actor_id,
            action="question_updated",
            details={
                "quiz_id": quiz.id,
                "question_id": row.id,
                "previous_revision": changes.expected_revision,
                "revision": row.revision,
                "quiz_revision": quiz.revision,
                "fields": sorted(changed_fields),
                "previous_status": previous_status.value,
                "status": quiz.status.value,
            },
        )
        return await self._question_details(row, for_update=True)

    async def review_question(
        self, question_id: int, expected_revision: int, *, actor_id: int
    ) -> QuestionDetails:
        quiz, row = await self._lock_question(question_id, expected_revision)
        details = await self._question_details(row, for_update=True)
        question, _, sources = self._content(
            details, QuestionChanges(expected_revision)
        )
        await self._validate_sources(quiz.topic_id, question, sources)
        if not row.is_reviewed:
            previous_status = quiz.status
            row.is_reviewed = True
            quiz.status = QuizStatus.DRAFT
            quiz.revision += 1
            await self.quizzes.flush()
            await self.quizzes.refresh(row)
            await self.audit.log(
                user_id=actor_id,
                action="question_reviewed",
                details={
                    "quiz_id": quiz.id,
                    "question_id": row.id,
                    "revision": row.revision,
                    "quiz_revision": quiz.revision,
                    "previous_status": previous_status.value,
                    "status": quiz.status.value,
                },
            )
        return details

    async def mark_ready(
        self, quiz_id: int, expected_revision: int, *, actor_id: int
    ) -> QuizDetails:
        quiz = await self._lock_quiz(quiz_id, expected_revision)
        details = await self._quiz_details(quiz, for_update=True)
        await self._validate_quiz(details)
        if quiz.status != QuizStatus.READY:
            quiz.status = QuizStatus.READY
            quiz.revision += 1
            await self.quizzes.flush()
            await self.quizzes.refresh(quiz)
            await self.audit.log(
                user_id=actor_id,
                action="quiz_ready",
                details={
                    "quiz_id": quiz.id,
                    "previous_revision": expected_revision,
                    "revision": quiz.revision,
                    "previous_status": QuizStatus.DRAFT.value,
                    "status": quiz.status.value,
                    "question_revisions": [
                        {"id": item.question.id, "revision": item.question.revision}
                        for item in details.questions
                    ],
                },
            )
        return details
