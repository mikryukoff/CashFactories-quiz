import os
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from backend.app.api.dependencies import get_topic_service
from backend.app.application.security.bootstrap_admin import ensure_admin_user_from_env
from backend.app.config import get_config
from backend.app.domain.enums import SourceStatus, SourceType
from backend.app.domain.models.quiz import Topic
from backend.app.infrastructure.db.database import close_database, get_session_factory
from backend.app.infrastructure.db.models.catalog import SourceORM
from backend.app.infrastructure.repositories.source_repository import SourceRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository
from backend.app.main import create_app

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("COMMON_TEST_PASSWORD"),
        reason="Requires disposable common_test database",
    ),
]


@pytest.fixture(autouse=True)
async def isolation() -> AsyncIterator[None]:
    db = get_config().database
    assert (db.host, db.db_name, db.user) == ("127.0.0.1", "common_test", "common_test")
    try:
        yield
    finally:
        await close_database()


async def test_upsert_and_source_versions() -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    topic = Topic(
        external_id=uuid4().hex,
        title="Before",
        description="Description",
        category="other",
        source_url="https://ru.wikipedia.org/wiki/Example",
        image_url=None,
        popularity_value=100,
        popularity_rank=1,
        popularity_date=now.date(),
        fetched_at=now,
    )
    async with get_session_factory().begin() as session:
        repo = TopicRepository(session)
        first = await repo.upsert(topic)
        topic_id = first.id

        def material(content: str, revision: int) -> SourceORM:
            return SourceORM(
                topic_id=topic_id,
                type=SourceType.ARTICLE,
                title="Example",
                url="https://ru.wikipedia.org/wiki/Example",
                content=content,
                source_metadata={"revision": revision},
                status=SourceStatus.READY,
                fetched_at=now,
            )

        sources = SourceRepository(session)
        old = (await sources.add_versions(topic_id, [material("old", 1)]))[0]
        old_id = old.id
        new = await repo.upsert(replace(topic, title="After", popularity_value=200))
        assert new.id == topic_id and new.title == "After"
        await repo.upsert(
            replace(
                topic, popularity_date=now.date() - timedelta(days=1), title="Stale"
            )
        )
        assert (await repo.get_by_id(topic_id)).title == "After"
        incomplete = await repo.upsert(replace(topic, external_id=uuid4().hex))
        incomplete_id = incomplete.id
        assert (await sources.add_versions(topic_id, [material("old", 1)]))[
            0
        ].id == old_id
        assert (await sources.add_versions(topic_id, [material("new", 2)]))[
            0
        ].id != old_id
    async with get_session_factory()() as session:
        saved = await SourceRepository(session).list_for_topic(topic_id)
        assert [(r.content, r.source_metadata["revision"]) for r in saved] == [
            ("old", 1),
            ("new", 2),
        ]
        visible = await TopicRepository(session).list_popular(materialized_only=True)
        assert topic_id in {row.id for row in visible}
        assert incomplete_id not in {row.id for row in visible}


async def test_role_guard_for_refresh() -> None:
    await ensure_admin_user_from_env()
    app = create_app()
    service = AsyncMock()
    service.refresh.return_value = []
    service.list_topics.return_value = []
    app.dependency_overrides[get_topic_service] = lambda: service
    sec = get_config().security

    def client() -> AsyncClient:
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    async with client() as admin, client() as user:
        assert (await user.post("/api/topics/refresh")).status_code == 401
        assert (
            await admin.post(
                "/auth/login",
                json={
                    "username": sec.bootstrap_admin_username,
                    "password": sec.bootstrap_admin_password,
                },
            )
        ).status_code == 200
        created = (
            await admin.post("/admin/users", json={"username": uuid4().hex})
        ).json()
        force = await user.post(
            "/auth/login",
            json={
                "username": created["username"],
                "password": created["temporary_password"],
            },
        )
        assert force.status_code == 403
        password = "Fixture#123456"
        assert (
            await user.post(
                "/auth/change-password",
                json={
                    "change_password_token": force.json()["change_password_token"],
                    "new_password": password,
                },
            )
        ).status_code == 200
        assert (
            await user.post(
                "/auth/login",
                json={"username": created["username"], "password": password},
            )
        ).status_code == 200
        assert (await user.get("/api/topics")).status_code == 200
        assert (await user.post("/api/topics/refresh")).status_code == 403
        assert (await admin.post("/api/topics/refresh")).status_code == 200
        service.refresh.assert_awaited_once()
