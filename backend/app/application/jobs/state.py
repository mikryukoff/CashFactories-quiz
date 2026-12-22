from datetime import UTC, datetime

from backend.app.application.exceptions import ConflictError
from backend.app.domain.enums import GenerationStage, GenerationStatus
from backend.app.infrastructure.db.models.catalog import GenerationJobORM

STAGE_PROGRESS = {
    GenerationStage.FETCHING_SOURCES: 5,
    GenerationStage.LOADING_MEDIA: 20,
    GenerationStage.EXTRACTING_FACTS: 35,
    GenerationStage.GENERATING_QUESTIONS: 55,
    GenerationStage.VALIDATING_QUESTIONS: 75,
    GenerationStage.SAVING_RESULTS: 90,
}


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def require_attempt(job: GenerationJobORM, attempt: int | None) -> None:
    if attempt is None:
        valid = job.status == GenerationStatus.PENDING
    else:
        valid = job.status == GenerationStatus.RUNNING and job.retry_count == attempt
    if not valid:
        raise ConflictError("Generation attempt is no longer active")


def complete(job: GenerationJobORM) -> None:
    job.status = GenerationStatus.COMPLETED
    job.stage = GenerationStage.SAVING_RESULTS
    job.progress = 100
    job.error_message = None
    job.finished_at = now()


def fail(job: GenerationJobORM, message: str) -> None:
    job.status = GenerationStatus.FAILED
    job.error_message = message
    job.finished_at = now()
