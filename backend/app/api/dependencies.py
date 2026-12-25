from collections.abc import Awaitable, Callable
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.application.exceptions import ForbiddenError, UnauthorizedError
from backend.app.application.jobs.service import GenerationJobService
from backend.app.application.security.audit_service import AuditService, record_denial
from backend.app.application.services.adaptation_service import AdaptationService
from backend.app.application.services.admin_users_service import AdminUsersService
from backend.app.application.services.attempt_service import AttemptService
from backend.app.application.services.auth_service import AuthService
from backend.app.application.services.quiz_editor import QuizEditorService
from backend.app.application.services.topic_service import TopicService
from backend.app.config import Config, get_config
from backend.app.domain.models.user import UserRole
from backend.app.infrastructure.db.database import (
    get_async_session,
    get_session_factory,
)
from backend.app.infrastructure.db.models.user import UserORM
from backend.app.infrastructure.repositories.adaptation_repository import (
    AdaptationRepository,
)
from backend.app.infrastructure.repositories.attempt_repository import AttemptRepository
from backend.app.infrastructure.repositories.audit_repository import AuditRepository
from backend.app.infrastructure.repositories.generation_job_repository import (
    GenerationJobRepository,
)
from backend.app.infrastructure.repositories.quiz_repository import QuizRepository
from backend.app.infrastructure.repositories.session_repository import SessionRepository
from backend.app.infrastructure.repositories.source_repository import SourceRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository
from backend.app.infrastructure.repositories.user_repository import UserRepository
from backend.app.security.file_encryption import FileEncryptionService
from backend.app.security.tokens import ACCESS_COOKIE_NAME, decode_access_token

# Finish commit before FastAPI sends the successful response.
DbSession = Annotated[AsyncSession, Depends(get_async_session, scope="function")]


def get_topic_repository(session: DbSession) -> TopicRepository:
    return TopicRepository(session)


def get_source_repository(session: DbSession) -> SourceRepository:
    return SourceRepository(session)


def get_generation_job_repository(session: DbSession) -> GenerationJobRepository:
    return GenerationJobRepository(session)


def get_quiz_repository(session: DbSession) -> QuizRepository:
    return QuizRepository(session)


def get_attempt_repository(session: DbSession) -> AttemptRepository:
    return AttemptRepository(session)


def get_adaptation_repository(session: DbSession) -> AdaptationRepository:
    return AdaptationRepository(session)


def get_sessions(session: DbSession) -> SessionRepository:
    return SessionRepository(session)


def get_user_repository(
    session: DbSession,
) -> UserRepository:
    return UserRepository(session)


def get_audit_repository(
    session: DbSession,
) -> AuditRepository:
    return AuditRepository(session)


def get_audit_service(
    repo: AuditRepository = Depends(get_audit_repository),
) -> AuditService:
    return AuditService(repo=repo)


def get_quiz_editor(
    quizzes: QuizRepository = Depends(get_quiz_repository),
    topics: TopicRepository = Depends(get_topic_repository),
    sources: SourceRepository = Depends(get_source_repository),
    audit: AuditService = Depends(get_audit_service),
    config: Config = Depends(get_config),
) -> QuizEditorService:
    return QuizEditorService(
        quizzes, topics, sources, Path(config.user_data.base_path) / "media", audit
    )


def get_auth_service(
    users: UserRepository = Depends(get_user_repository),
    sessions: SessionRepository = Depends(get_sessions),
    audit: AuditService = Depends(get_audit_service),
    config: Config = Depends(get_config),
) -> AuthService:
    return AuthService(sessions=sessions, users=users, audit=audit, config=config)


def get_adaptation_service(
    repository: AdaptationRepository = Depends(get_adaptation_repository),
    topics: TopicRepository = Depends(get_topic_repository),
) -> AdaptationService:
    return AdaptationService(repository, topics)


def get_attempt_service(
    attempts: AttemptRepository = Depends(get_attempt_repository),
    editor: QuizEditorService = Depends(get_quiz_editor),
    adaptation: AdaptationService = Depends(get_adaptation_service),
    config: Config = Depends(get_config),
) -> AttemptService:
    return AttemptService(
        attempts, editor, Path(config.user_data.base_path) / "media", adaptation
    )


def get_admin_users_service(
    users: UserRepository = Depends(get_user_repository),
    sessions: SessionRepository = Depends(get_sessions),
    audit: AuditService = Depends(get_audit_service),
    config: Config = Depends(get_config),
) -> AdminUsersService:
    return AdminUsersService(sessions=sessions, users=users, audit=audit, config=config)


@lru_cache
def get_file_encryption_service() -> FileEncryptionService:
    return FileEncryptionService(get_config().security.file_encryption_key)


async def get_current_user(
    request: Request,
    sessions: SessionRepository = Depends(get_sessions),
    config: Config = Depends(get_config),
    users: UserRepository = Depends(get_user_repository),
) -> UserORM:
    token = request.cookies.get(ACCESS_COOKIE_NAME)
    if not token:
        raise UnauthorizedError("Authentication required")

    payload = decode_access_token(token, config)
    user = await users.get_by_id(int(payload["sub"]))
    if (
        user is None
        or not user.is_active
        or user.force_password_change
        or not await sessions.active(user.id, payload.get("grant", ""))
    ):
        raise UnauthorizedError("Invalid user")
    return user


async def get_current_user_optional(
    request: Request,
    sessions: SessionRepository = Depends(get_sessions),
    config: Config = Depends(get_config),
    users: UserRepository = Depends(get_user_repository),
) -> UserORM | None:
    token = request.cookies.get(ACCESS_COOKIE_NAME)
    if not token:
        return None
    try:
        payload = decode_access_token(token, config)
    except UnauthorizedError:
        return None
    user = await users.get_by_id(int(payload["sub"]))
    if (
        user is None
        or not user.is_active
        or user.force_password_change
        or not await sessions.active(user.id, payload.get("grant", ""))
    ):
        return None
    return user


def require_roles(
    roles: list[UserRole],
) -> Callable[..., Awaitable[UserORM]]:
    async def _guard(
        request: Request, user: UserORM = Depends(get_current_user)
    ) -> UserORM:
        if user.role not in roles:
            await record_denial(
                "access_denied",
                ip=request.client.host if request.client else "unknown",
                user_id=user.id,
            )
            raise ForbiddenError("Insufficient permissions")
        return user

    return _guard


def get_topic_service(request: Request) -> TopicService:
    service: TopicService = request.app.state.topic_service
    return service


def get_generation_service(
    config: Config = Depends(get_config),
) -> GenerationJobService:
    return GenerationJobService(llm_enabled=config.llm.enabled)


async def get_refresh_editor(request: Request) -> UserORM:
    """Finish authentication before starting external network requests."""
    async with get_session_factory()() as session:
        user = await get_current_user(
            request, SessionRepository(session), get_config(), UserRepository(session)
        )
        return await require_roles([UserRole.ADMIN])(request, user)
