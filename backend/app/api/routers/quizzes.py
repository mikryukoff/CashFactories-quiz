from fastapi import APIRouter, Depends

from backend.app.api.dependencies import (
    get_current_user,
    get_quiz_editor,
    require_roles,
)
from backend.app.api.schemas.quiz import (
    EditorEvidenceOut,
    EditorOptionOut,
    EditorQuestionOut,
    EditorQuizOut,
    EditorSourceOut,
    QuestionPatchRequest,
    QuizPatchRequest,
    QuizSummaryOut,
    RevisionRequest,
)
from backend.app.application.services.quiz_editor import (
    QuestionDetails,
    QuizDetails,
    QuizEditorService,
)
from backend.app.domain.models.user import UserRole
from backend.app.infrastructure.db.models.user import UserORM

router = APIRouter(prefix="/api", tags=["Quizzes"])
editor = require_roles([UserRole.ADMIN])


def question_response(details: QuestionDetails) -> EditorQuestionOut:
    return EditorQuestionOut.model_validate(details.question).model_copy(
        update={
            "options": [EditorOptionOut.model_validate(o) for o in details.options],
            "sources": [
                EditorEvidenceOut(
                    id=item.link.id,
                    source_id=item.link.source_id,
                    evidence=item.link.evidence,
                    source=EditorSourceOut.model_validate(item.source),
                )
                for item in details.sources
            ],
            "image_source": EditorSourceOut.model_validate(details.image_source)
            if details.image_source is not None
            else None,
        }
    )


def quiz_response(details: QuizDetails) -> EditorQuizOut:
    return EditorQuizOut.model_validate(details.quiz).model_copy(
        update={"questions": [question_response(q) for q in details.questions]}
    )


@router.get("/topics/{topic_id}/quizzes", response_model=list[QuizSummaryOut])
async def list_quizzes(
    topic_id: int,
    user: UserORM = Depends(get_current_user),
    service: QuizEditorService = Depends(get_quiz_editor),
) -> list[QuizSummaryOut]:
    return [
        QuizSummaryOut.model_validate(quiz)
        for quiz in await service.list_quizzes(topic_id, user.role)
    ]


@router.get("/quizzes/{quiz_id}", response_model=EditorQuizOut | QuizSummaryOut)
async def get_quiz(
    quiz_id: int,
    user: UserORM = Depends(get_current_user),
    service: QuizEditorService = Depends(get_quiz_editor),
) -> EditorQuizOut | QuizSummaryOut:
    details = await service.get_quiz(quiz_id, user.role)
    if isinstance(details, QuizDetails):
        return quiz_response(details)
    return QuizSummaryOut.model_validate(details)


@router.patch("/quizzes/{quiz_id}", response_model=EditorQuizOut)
async def patch_quiz(
    quiz_id: int,
    body: QuizPatchRequest,
    actor: UserORM = Depends(editor),
    service: QuizEditorService = Depends(get_quiz_editor),
) -> EditorQuizOut:
    return quiz_response(
        await service.patch_quiz(
            quiz_id,
            body.expected_revision,
            title=body.title,
            description=body.description,
            actor_id=actor.id,
        )
    )


@router.patch("/questions/{question_id}", response_model=EditorQuestionOut)
async def patch_question(
    question_id: int,
    body: QuestionPatchRequest,
    actor: UserORM = Depends(editor),
    service: QuizEditorService = Depends(get_quiz_editor),
) -> EditorQuestionOut:
    return question_response(
        await service.patch_question(
            question_id, body.to_changes(question_id), actor_id=actor.id
        )
    )


@router.post("/questions/{question_id}/review", response_model=EditorQuestionOut)
async def review_question(
    question_id: int,
    body: RevisionRequest,
    actor: UserORM = Depends(editor),
    service: QuizEditorService = Depends(get_quiz_editor),
) -> EditorQuestionOut:
    return question_response(
        await service.review_question(
            question_id, body.expected_revision, actor_id=actor.id
        )
    )


@router.post("/quizzes/{quiz_id}/ready", response_model=EditorQuizOut)
async def mark_ready(
    quiz_id: int,
    body: RevisionRequest,
    actor: UserORM = Depends(editor),
    service: QuizEditorService = Depends(get_quiz_editor),
) -> EditorQuizOut:
    return quiz_response(
        await service.mark_ready(quiz_id, body.expected_revision, actor_id=actor.id)
    )
