"""Прикладные ошибки. Базовые классы — в shared; сюда доменные подклассы."""

from backend.app.shared.exceptions import (
    ApplicationError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    TooManyRequestsError,
    UnauthorizedError,
    ValidationError,
)

__all__ = [
    "ApplicationError",
    "ConflictError",
    "ForbiddenError",
    "InsufficientGenerationMaterialsError",
    "InvalidGeneratedPackageError",
    "LLMGenerationError",
    "QuizValidationError",
    "QuizNotReadyError",
    "GameplayMediaUnavailableError",
    "RevisionConflictError",
    "NotFoundError",
    "TooManyRequestsError",
    "UnauthorizedError",
    "UserNotFoundError",
    "UsernameTakenError",
    "ValidationError",
]


class UserNotFoundError(NotFoundError):
    error_code = "user_not_found"

    def __init__(self, user_id: int) -> None:
        super().__init__(
            f"User with id={user_id} not found",
            details={"user_id": user_id},
        )


class UsernameTakenError(ConflictError):
    error_code = "username_taken"

    def __init__(self, username: str) -> None:
        super().__init__(
            f"Username '{username}' is already taken",
            details={"username": username},
        )


class InsufficientGenerationMaterialsError(ValidationError):
    error_code = "insufficient_generation_materials"


class InvalidGeneratedPackageError(ValidationError):
    error_code = "invalid_generated_package"


class QuizValidationError(ValidationError):
    error_code = "quiz_validation_error"


class QuizNotReadyError(ConflictError):
    error_code = "quiz_not_ready"


class GameplayMediaUnavailableError(ApplicationError):
    error_code = "gameplay_media_unavailable"
    status_code = 503


class RevisionConflictError(ConflictError):
    error_code = "revision_conflict"

    def __init__(self, resource_id: int, expected: int, current: int) -> None:
        super().__init__(
            "Resource was modified. Reload it before editing.",
            details={
                "id": resource_id,
                "expected_revision": expected,
                "current_revision": current,
            },
        )


class LLMGenerationError(ApplicationError):
    status_code = 503
    error_code = "llm_generation_failed"

    def __init__(self, reason: str) -> None:
        descriptions = {
            "disabled": "LLM is disabled.",
            "timeout": "LLM request timed out.",
            "network_error": "LLM provider is unavailable.",
            "rate_limited": "LLM provider rate limit reached.",
            "http_error": "LLM provider returned an HTTP error.",
            "input_too_large": "LLM input exceeds the configured limit.",
            "response_too_large": "LLM response exceeds the configured limit.",
            "invalid_response": "LLM response is not a valid structured package.",
            "unknown_question": "LLM selected an unknown question.",
            "invalid_answer": "LLM selected an unsupported correct answer.",
            "invalid_evidence": "LLM selected unsupported evidence.",
            "invalid_package": "LLM package failed validation.",
        }
        message = descriptions.get(reason, "LLM generation failed.")
        super().__init__(f"{message} Retry with rules.", details={"reason": reason})
