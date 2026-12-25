from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from backend.app.api.dependencies import get_attempt_service, get_current_user
from backend.app.api.schemas.gameplay import (
    AnswerOut,
    AnswerRequest,
    AttemptHistoryItem,
    AttemptHistoryOut,
    AttemptOut,
    AttemptResultOut,
    AttemptStartRequest,
    GameplayOptionOut,
    GameplaySourceOut,
    MechanicStatisticsOut,
    NextCompletedOut,
    NextQuestionOut,
    QuestionResultOut,
)
from backend.app.application.services.attempt_service import (
    AttemptDetails,
    AttemptService,
    ShownQuestion,
)
from backend.app.domain.enums import AttemptStatus
from backend.app.infrastructure.db.models.gameplay import AttemptORM
from backend.app.infrastructure.db.models.user import UserORM

router = APIRouter(prefix="/api", tags=["Gameplay"])


def attempt_response(details: AttemptDetails) -> AttemptOut:
    attempt = details.attempt
    return AttemptOut(
        id=attempt.id,
        quiz_id=attempt.quiz_id,
        status=attempt.status,
        preview=attempt.preview,
        score=attempt.score,
        max_score=attempt.max_score,
        total_questions=len(details.questions),
        answered_questions=details.answered_questions,
        started_at=attempt.started_at,
    )


@router.post("/quizzes/{quiz_id}/attempts", response_model=AttemptOut)
async def start_attempt(
    quiz_id: int,
    body: AttemptStartRequest,
    user: UserORM = Depends(get_current_user),
    service: AttemptService = Depends(get_attempt_service),
) -> AttemptOut:
    return attempt_response(
        await service.start(
            quiz_id, user.id, user.role, str(body.request_id), body.preview
        )
    )


def question_image_url(attempt_id: int, question_id: int) -> str:
    return f"/api/attempts/{attempt_id}/questions/{question_id}/image"


@router.get(
    "/attempts/{attempt_id}/next", response_model=NextQuestionOut | NextCompletedOut
)
async def next_question(
    attempt_id: int,
    user: UserORM = Depends(get_current_user),
    service: AttemptService = Depends(get_attempt_service),
) -> NextQuestionOut | NextCompletedOut:
    details, current = await service.next_question(attempt_id, user.id)
    progress = {
        "attempt_id": attempt_id,
        "total_questions": len(details.questions),
        "answered_questions": details.answered_questions,
        "score": details.attempt.score,
        "max_score": details.attempt.max_score,
    }
    if current is None:
        return NextCompletedOut.model_validate(progress)
    snapshot = current.snapshot
    return NextQuestionOut.model_validate(
        {
            **progress,
            "attempt_question_id": current.row.id,
            "position": current.row.shown_position,
            "text": snapshot.text,
            "mechanic": snapshot.mechanic,
            "difficulty": snapshot.difficulty,
            "options": [
                GameplayOptionOut(id=o.id, text=o.text) for o in snapshot.options
            ],
            "image_url": question_image_url(attempt_id, current.row.id)
            if snapshot.image
            else None,
        }
    )


@router.get(
    "/attempts/{attempt_id}/questions/{question_id}/image",
    response_model=None,
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
async def attempt_image(
    attempt_id: int,
    question_id: int,
    user: UserORM = Depends(get_current_user),
    service: AttemptService = Depends(get_attempt_service),
) -> Response:
    return Response(
        await service.image(attempt_id, question_id, user.id),
        media_type="image/png",
        headers={"X-Content-Type-Options": "nosniff"},
    )


def answered_fields(attempt_id: int, question: ShownQuestion) -> dict[str, object]:
    row, snapshot = question.row, question.snapshot
    return {
        "attempt_question_id": row.id,
        "difficulty": snapshot.difficulty,
        "adaptation": question.event,
        "selected_option_id": row.selected_option_id,
        "correct_option_id": snapshot.correct_option_id,
        "is_correct": row.is_correct,
        "answered_at": row.answered_at,
        "explanation": snapshot.explanation,
        "sources": [
            GameplaySourceOut.model_validate(source) for source in snapshot.sources
        ],
        "awarded_points": int(row.is_correct is True),
        "image_url": question_image_url(attempt_id, row.id) if snapshot.image else None,
    }


@router.post("/attempts/{attempt_id}/answers", response_model=AnswerOut)
async def answer_question(
    attempt_id: int,
    body: AnswerRequest,
    user: UserORM = Depends(get_current_user),
    service: AttemptService = Depends(get_attempt_service),
) -> AnswerOut:
    details, question = await service.answer(
        attempt_id, user.id, body.attempt_question_id, body.selected_option_id
    )
    return AnswerOut.model_validate(
        {
            **answered_fields(attempt_id, question),
            "score": details.attempt.score,
            "max_score": details.attempt.max_score,
            "answered_questions": details.answered_questions,
            "remaining_questions": len(details.questions) - details.answered_questions,
            "status": details.attempt.status,
        }
    )


def history_item(attempt: AttemptORM, answered: int) -> AttemptHistoryItem:
    return AttemptHistoryItem.model_validate(
        {
            "attempt_id": attempt.id,
            "quiz_id": attempt.quiz_id,
            "quiz_title": attempt.quiz_title,
            "quiz_revision": attempt.quiz_revision,
            "topic_id": attempt.topic_id,
            "status": attempt.status,
            "preview": attempt.preview,
            "score": attempt.score,
            "max_score": attempt.max_score,
            "answered_questions": answered,
            "started_at": attempt.started_at,
            "completed_at": attempt.completed_at,
        }
    )


@router.get("/attempts/{attempt_id}/result", response_model=AttemptResultOut)
async def attempt_result(
    attempt_id: int,
    user: UserORM = Depends(get_current_user),
    service: AttemptService = Depends(get_attempt_service),
) -> AttemptResultOut:
    result = await service.result(attempt_id, user.id)
    details = result.details
    questions = [
        QuestionResultOut.model_validate(
            {
                **answered_fields(attempt_id, item),
                "position": item.row.shown_position,
                "source_position": item.snapshot.position,
                "question_revision": item.snapshot.revision,
                "text": item.snapshot.text,
                "mechanic": item.snapshot.mechanic,
                "options": [
                    GameplayOptionOut(id=o.id, text=o.text)
                    for o in item.snapshot.options
                ],
            }
        )
        for item in result.questions
    ]
    return AttemptResultOut.model_validate(
        {
            **history_item(details.attempt, details.answered_questions).model_dump(),
            "correct_answers": details.correct_answers,
            "incorrect_answers": len(details.questions) - details.correct_answers,
            "accuracy": result.accuracy,
            "mechanics": [
                MechanicStatisticsOut.model_validate(m) for m in result.mechanics
            ],
            "questions": questions,
        }
    )


@router.get("/attempts", response_model=AttemptHistoryOut)
async def attempt_history(
    quiz_id: Annotated[int | None, Query(ge=1, le=2147483647)] = None,
    topic_id: Annotated[int | None, Query(ge=1, le=2147483647)] = None,
    status: AttemptStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
    user: UserORM = Depends(get_current_user),
    service: AttemptService = Depends(get_attempt_service),
) -> AttemptHistoryOut:
    rows, total = await service.history(
        user.id,
        quiz_id=quiz_id,
        topic_id=topic_id,
        status=status,
        limit=limit,
        offset=offset,
    )
    return AttemptHistoryOut(
        items=[history_item(row, answered) for row, answered in rows],
        total=total,
        limit=limit,
        offset=offset,
    )
