from typing import Literal

from fastapi import APIRouter, Depends, Query

from backend.app.api.dependencies import (
    get_current_user,
    get_refresh_editor,
    get_topic_service,
    require_roles,
)
from backend.app.api.schemas.source import SourceOut
from backend.app.api.schemas.topic import TopicOut
from backend.app.application.services.topic_service import TopicService
from backend.app.domain.models.user import UserRole
from backend.app.infrastructure.db.models.user import UserORM

router = APIRouter(prefix="/api/topics", tags=["Topics"])
editor = require_roles([UserRole.ADMIN])


@router.get("", response_model=list[TopicOut])
async def list_topics(
    _: UserORM = Depends(get_current_user),
    service: TopicService = Depends(get_topic_service),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    source: Literal["wikimedia", "synthetic", "offline"] = "wikimedia",
) -> list[TopicOut]:
    return [
        TopicOut.model_validate(t)
        for t in await service.list_topics(limit, offset, source)
    ]


@router.post("/refresh", response_model=list[TopicOut])
async def refresh_topics(
    _: UserORM = Depends(get_refresh_editor),
    service: TopicService = Depends(get_topic_service),
    rank: int | None = Query(None, ge=1, le=1000),
    limit: int = Query(6, ge=1, le=10),
    source: Literal["wikimedia", "synthetic", "offline"] = "wikimedia",
) -> list[TopicOut]:
    rows = (
        await service.refresh(limit, source, rank=rank)
        if rank is not None
        else await service.refresh(limit, source)
    )
    return [TopicOut.model_validate(t) for t in rows]


@router.get("/{topic_id}", response_model=TopicOut)
async def get_topic(
    topic_id: int,
    _: UserORM = Depends(get_current_user),
    service: TopicService = Depends(get_topic_service),
) -> TopicOut:
    return TopicOut.model_validate(await service.get_topic(topic_id))


@router.get("/{topic_id}/sources", response_model=list[SourceOut])
async def list_sources(
    topic_id: int,
    _: UserORM = Depends(editor),
    service: TopicService = Depends(get_topic_service),
) -> list[SourceOut]:
    return [SourceOut.model_validate(s) for s in await service.list_sources(topic_id)]
