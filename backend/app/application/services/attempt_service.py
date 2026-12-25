"""Transactional gameplay based on the original immutable question snapshots."""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError as SchemaValidationError

from backend.app.application.exceptions import (
    ConflictError,
    ForbiddenError,
    GameplayMediaUnavailableError,
    NotFoundError,
    QuizNotReadyError,
    QuizValidationError,
    ValidationError,
)
from backend.app.application.services.adaptation_service import AdaptationService
from backend.app.application.services.attempt_snapshot import (
    QuestionSnapshot,
    SnapshotImage,
    SnapshotOption,
    SnapshotSource,
)
from backend.app.application.services.quiz_editor import (
    QuestionDetails,
    QuizEditorService,
)
from backend.app.domain.difficulty_policy import question_priority
from backend.app.domain.enums import AttemptStatus, Difficulty, QuizStatus
from backend.app.domain.gameplay import (
    MechanicStatistics,
    accuracy,
    mechanic_statistics,
)
from backend.app.domain.models.user import UserRole
from backend.app.domain.quiz_generation import QUESTIONS_PER_QUIZ
from backend.app.infrastructure.clients.http import WikimediaError
from backend.app.infrastructure.db.models.gameplay import (
    AdaptationEventORM,
    AttemptORM,
    AttemptQuestionORM,
)
from backend.app.infrastructure.files.stored_media import (
    gameplay_image,
    verify_stored_image,
)
from backend.app.infrastructure.repositories.attempt_repository import AttemptRepository


@dataclass(frozen=True, slots=True)
class AttemptDetails:
    attempt: AttemptORM
    questions: tuple[AttemptQuestionORM, ...]

    @property
    def answered_questions(self) -> int:
        return sum(q.answered_at is not None for q in self.questions)

    @property
    def correct_answers(self) -> int:
        return sum(q.is_correct is True for q in self.questions)


@dataclass(frozen=True, slots=True)
class ShownQuestion:
    row: AttemptQuestionORM
    snapshot: QuestionSnapshot
    event: AdaptationEventORM | None = None


@dataclass(frozen=True, slots=True)
class AttemptResult:
    details: AttemptDetails
    questions: tuple[ShownQuestion, ...]
    mechanics: tuple[MechanicStatistics, ...]
    accuracy: float


def read_snapshot(row: AttemptQuestionORM) -> QuestionSnapshot:
    try:
        snapshot = QuestionSnapshot.model_validate(row.question_snapshot)
    except SchemaValidationError as exc:
        raise ConflictError("Attempt snapshot is unavailable") from exc
    if (
        snapshot.question_id != row.question_id
        or snapshot.revision != row.question_revision
        or snapshot.difficulty != row.difficulty
    ):
        raise ConflictError("Attempt snapshot is inconsistent")
    return snapshot


def make_snapshot(details: QuestionDetails) -> QuestionSnapshot:
    row = details.question
    sources = []
    for item in details.sources:
        source = item.source
        metadata = source.source_metadata
        image_metadata = metadata.get("image")
        attribution = image_metadata if isinstance(image_metadata, dict) else metadata
        sources.append(
            SnapshotSource.model_validate(
                {
                    "id": source.id,
                    "type": source.type,
                    "title": source.title,
                    "url": source.url,
                    "evidence": item.link.evidence,
                    "fetched_at": source.fetched_at,
                    "fingerprint": metadata.get("fingerprint"),
                    "revision": metadata.get("revision"),
                    "license": source.license,
                    "author": source.author,
                    "attribution": attribution.get("attribution"),
                    "license_url": attribution.get("license_url"),
                }
            )
        )
    image = None
    if details.image_source is not None:
        source = details.image_source
        metadata = source.source_metadata
        nested = metadata.get("image")
        image_data = nested if isinstance(nested, dict) else metadata
        image = SnapshotImage.model_validate(
            {
                "source_id": source.id,
                "media_path": source.media_path,
                **{
                    key: image_data.get(key)
                    for key in ("sha256", "mime", "width", "height")
                },
            }
        )
    return QuestionSnapshot(
        version=1,
        question_id=row.id,
        revision=row.revision,
        position=row.position,
        text=row.text,
        mechanic=row.type,
        difficulty=Difficulty(row.difficulty),
        explanation=row.explanation,
        options=tuple(SnapshotOption(id=o.id, text=o.text) for o in details.options),
        correct_option_id=next(o.id for o in details.options if o.is_correct),
        sources=tuple(sources),
        image=image,
    )


class AttemptService:
    def __init__(
        self,
        attempts: AttemptRepository,
        editor: QuizEditorService,
        media_root: Path,
        adaptation: AdaptationService,
    ) -> None:
        self.attempts = attempts
        self.editor = editor
        self.media_root = media_root
        self.adaptation = adaptation

    async def start(
        self, quiz_id: int, user_id: int, role: UserRole, request_id: str, preview: bool
    ) -> AttemptDetails:
        if preview and role != UserRole.ADMIN:
            raise ForbiddenError("Preview requires editor permissions")
        # Parent quiz is locked before its children, matching editor mutations.
        quiz = await self.editor.quizzes.get_by_id(quiz_id, for_update=True)
        if quiz is None:
            raise NotFoundError("Quiz not found")
        attempt, created = await self.attempts.create_or_get(
            quiz, user_id, request_id, preview
        )
        if attempt.quiz_id != quiz_id or attempt.preview != preview:
            raise ConflictError("Request ID already belongs to another attempt")
        if not created:
            questions = await self.attempts.list_questions(attempt.id, for_update=True)
            return AttemptDetails(attempt, tuple(questions))
        if not preview and quiz.status != QuizStatus.READY:
            raise QuizNotReadyError("Quiz is not ready")
        try:
            details = await self.editor.playable_details(quiz, preview=preview)
            snapshots = [make_snapshot(item) for item in details.questions]
        except (SchemaValidationError, QuizValidationError, NotFoundError) as exc:
            # Snapshot validation errors may contain hidden answer data.
            raise QuizValidationError("Quiz cannot be played") from exc
        questions = []
        for snapshot in snapshots:
            questions.append(
                await self.attempts.add_question(
                    AttemptQuestionORM(
                        attempt_id=attempt.id,
                        question_id=snapshot.question_id,
                        question_revision=snapshot.revision,
                        difficulty=snapshot.difficulty,
                        question_snapshot=snapshot.model_dump(mode="json"),
                    )
                )
            )
        return AttemptDetails(attempt, tuple(questions))

    async def _owned(
        self, attempt_id: int, user_id: int, *, for_update: bool = False
    ) -> AttemptORM:
        attempt = await self.attempts.get_by_id(attempt_id, for_update=for_update)
        if attempt is None or attempt.user_id != user_id:
            raise NotFoundError("Attempt not found")
        if attempt.request_id is None or attempt.topic_id is None:
            raise ConflictError("Attempt was created before gameplay snapshots v1")
        return attempt

    async def _details(
        self, attempt_id: int, user_id: int, *, for_update: bool = False
    ) -> AttemptDetails:
        attempt = await self._owned(attempt_id, user_id, for_update=for_update)
        questions = await self.attempts.list_questions(
            attempt_id, for_update=for_update
        )
        if len(questions) != QUESTIONS_PER_QUIZ:
            raise ConflictError("Attempt snapshots are incomplete")
        details = AttemptDetails(attempt, tuple(questions))
        if (
            attempt.max_score != QUESTIONS_PER_QUIZ
            or attempt.score != details.correct_answers
            or (attempt.status == AttemptStatus.COMPLETED)
            != (details.answered_questions == QUESTIONS_PER_QUIZ)
            or (
                attempt.completed_at is not None
                and attempt.completed_at < attempt.started_at
            )
        ):
            raise ConflictError("Attempt progress is inconsistent")
        return details

    def _current(self, details: AttemptDetails) -> ShownQuestion | None:
        issued = [
            row
            for row in details.questions
            if row.shown_position is not None and row.answered_at is None
        ]
        if not issued:
            return None
        if (
            len(issued) != 1
            or issued[0].shown_position != details.answered_questions + 1
        ):
            raise ConflictError("Attempt progress is inconsistent")
        return ShownQuestion(issued[0], read_snapshot(issued[0]))

    async def _select_unseen(self, details: AttemptDetails) -> ShownQuestion:
        attempt = details.attempt
        assert attempt.topic_id is not None
        target = None
        if not attempt.preview:
            target = await self.adaptation.desired_level(
                attempt.user_id, attempt.topic_id
            )
        candidates = [
            ShownQuestion(row, read_snapshot(row))
            for row in details.questions
            if row.shown_position is None and row.answered_at is None
        ]
        if not candidates:
            raise ConflictError("Attempt progress is inconsistent")
        return min(
            candidates,
            key=lambda item: question_priority(
                target,
                item.snapshot.difficulty,
                item.snapshot.position,
                item.snapshot.question_id,
            ),
        )

    async def next_question(
        self, attempt_id: int, user_id: int
    ) -> tuple[AttemptDetails, ShownQuestion | None]:
        details = await self._details(attempt_id, user_id, for_update=True)
        if details.attempt.status == AttemptStatus.COMPLETED:
            return details, None
        current = self._current(details)
        if current is None:
            current = await self._select_unseen(details)
        position = details.answered_questions + 1
        image = current.snapshot.image
        if image is not None:
            try:
                await verify_stored_image(
                    self.media_root, image.media_path, image.model_dump(mode="json")
                )
            except WikimediaError as exc:
                raise GameplayMediaUnavailableError(
                    "Question image is unavailable"
                ) from exc
        if current.row.shown_position is None:
            current.row.shown_position = position
            await self.attempts.flush()
        return details, current

    async def image(self, attempt_id: int, question_id: int, user_id: int) -> bytes:
        await self._owned(attempt_id, user_id)
        row = await self.attempts.get_question(question_id)
        if row is None or row.attempt_id != attempt_id or row.shown_position is None:
            raise NotFoundError("Question image not found")
        image = read_snapshot(row).image
        if image is None:
            raise NotFoundError("Question image not found")
        try:
            return await gameplay_image(
                self.media_root, image.media_path, image.model_dump(mode="json")
            )
        except WikimediaError as exc:
            raise GameplayMediaUnavailableError(
                "Question image is unavailable"
            ) from exc

    async def answer(
        self, attempt_id: int, user_id: int, question_id: int, selected_option_id: int
    ) -> tuple[AttemptDetails, ShownQuestion]:
        # All writers acquire Attempt first, then its questions. Locking reads
        # observe the latest committed progress even under REPEATABLE READ.
        details = await self._details(attempt_id, user_id, for_update=True)
        attempt = details.attempt
        row = next((q for q in details.questions if q.id == question_id), None)
        if row is None:
            raise NotFoundError("Attempt question not found")
        snapshot = read_snapshot(row)
        event = None
        if row.answered_at is not None:
            if row.selected_option_id != selected_option_id:
                raise ConflictError("Answer has already been recorded")
            if not attempt.preview:
                events = await self.adaptation.answer_events([row.id], replay=True)
                event = events.get(row.id)
            return details, ShownQuestion(row, snapshot, event)
        current = self._current(details)
        if (
            attempt.status != AttemptStatus.ACTIVE
            or current is None
            or current.row.id != question_id
        ):
            raise ConflictError("Question has not been issued for answering")
        if selected_option_id not in {o.id for o in snapshot.options}:
            raise ValidationError("Option does not belong to this question")
        row.selected_option_id = selected_option_id
        row.is_correct = selected_option_id == snapshot.correct_option_id
        row.answered_at = max(
            attempt.started_at, datetime.now(UTC).replace(tzinfo=None, microsecond=0)
        )
        attempt.score = details.correct_answers
        if details.answered_questions == QUESTIONS_PER_QUIZ:
            attempt.status = AttemptStatus.COMPLETED
            attempt.completed_at = row.answered_at
        await self.attempts.flush()
        if not attempt.preview:
            assert attempt.topic_id is not None
            event = await self.adaptation.record_answer(
                user_id, attempt.topic_id, row.id, row.is_correct
            )
        return details, ShownQuestion(row, snapshot, event)

    async def result(self, attempt_id: int, user_id: int) -> AttemptResult:
        details = await self._details(attempt_id, user_id)
        attempt = details.attempt
        if attempt.status != AttemptStatus.COMPLETED:
            raise ConflictError("Attempt is not completed")
        events = (
            {}
            if attempt.preview
            else await self.adaptation.answer_events(
                [row.id for row in details.questions]
            )
        )
        questions = tuple(
            sorted(
                (
                    ShownQuestion(row, read_snapshot(row), events.get(row.id))
                    for row in details.questions
                ),
                key=lambda item: item.row.shown_position or 0,
            )
        )
        if any(
            item.row.shown_position != position
            or item.row.selected_option_id not in {o.id for o in item.snapshot.options}
            or item.row.is_correct
            != (item.row.selected_option_id == item.snapshot.correct_option_id)
            for position, item in enumerate(questions, 1)
        ):
            raise ConflictError("Attempt result is inconsistent")
        mechanics = mechanic_statistics(
            tuple(
                (item.snapshot.mechanic, item.row.is_correct is True)
                for item in questions
            )
        )
        return AttemptResult(
            details, questions, mechanics, accuracy(attempt.score, attempt.max_score)
        )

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
        return await self.attempts.history(
            user_id,
            quiz_id=quiz_id,
            topic_id=topic_id,
            status=status,
            limit=limit,
            offset=offset,
        )
