from fastapi import APIRouter, Depends, status

from backend.app.api.dependencies import get_generation_service, require_roles
from backend.app.api.schemas.generation import (
    GeneratedQuizOut,
    GenerationOut,
    GenerationRequest,
    GenerationRetryRequest,
)
from backend.app.application.jobs.service import GenerationJobService, JobDetails
from backend.app.domain.models.user import UserRole
from backend.app.infrastructure.db.models.user import UserORM

router = APIRouter(prefix="/api", tags=["Generation"])
editor = require_roles([UserRole.ADMIN])


def job_response(details: JobDetails) -> GenerationOut:
    return GenerationOut.model_validate(details.job).model_copy(
        update={
            "quizzes": [GeneratedQuizOut.model_validate(q) for q in details.quizzes]
        }
    )


@router.post(
    "/topics/{topic_id}/generate",
    response_model=GenerationOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def submit_generation(
    topic_id: int,
    body: GenerationRequest,
    user: UserORM = Depends(editor),
    service: GenerationJobService = Depends(get_generation_service),
) -> GenerationOut:
    return job_response(
        await service.submit(topic_id, user.id, body.request_id, body.generator_type)
    )


@router.get("/generation/{job_id}", response_model=GenerationOut)
async def generation_status(
    job_id: int,
    user: UserORM = Depends(editor),
    service: GenerationJobService = Depends(get_generation_service),
) -> GenerationOut:
    return job_response(await service.status(job_id, user.id))


@router.post(
    "/generation/{job_id}/retry",
    response_model=GenerationOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_generation(
    job_id: int,
    body: GenerationRetryRequest | None = None,
    user: UserORM = Depends(editor),
    service: GenerationJobService = Depends(get_generation_service),
) -> GenerationOut:
    retry = body or GenerationRetryRequest()
    return job_response(
        await service.retry(
            job_id, user.id, retry.generator_type, retry.expected_retry_count
        )
    )
