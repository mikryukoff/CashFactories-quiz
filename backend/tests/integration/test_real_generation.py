import os
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from backend.app.application.jobs.service import GenerationJobService
from backend.app.application.services import topic_service
from backend.app.application.services.generation_service import GenerationService
from backend.app.application.services.material_provider import (
    TopicMaterials,
    WikimediaProvider,
)
from backend.app.config import get_config
from backend.app.domain.enums import SourceStatus, SourceType
from backend.app.infrastructure.clients.http import WikimediaHTTP
from backend.app.infrastructure.db.database import close_database, get_session_factory
from backend.app.infrastructure.db.models import UserORM
from backend.app.infrastructure.db.models.catalog import SourceORM
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from backend.app.infrastructure.repositories.quiz_repository import QuizRepository
from backend.app.infrastructure.repositories.source_repository import SourceRepository

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("COMMON_TEST_PASSWORD"), reason="Disposable MySQL only"
    ),
]


async def test_archive_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = get_config()
    assert cfg.database.db_name == "common_test" and cfg.database.host == "127.0.0.1"
    monkeypatch.setattr(
        topic_service,
        "get_config",
        lambda: replace(cfg, user_data=replace(cfg.user_data, base_path=str(tmp_path))),
    )

    def forbidden(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Network access")

    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(forbidden)
        ) as client:
            svc = topic_service.TopicService(WikimediaHTTP(client))
            topics = await svc.refresh(source="offline")
            assert len(topics) == 3
            assert [t.id for t in topics] == [
                t.id for t in await svc.list_topics(10, 0, "offline")
            ]
            assert not {t.id for t in topics}.intersection(
                t.id for t in await svc.list_topics(100, 0)
            )
            async with get_session_factory().begin() as session:
                user = UserORM(username=uuid4().hex, password_hash="unusable")
                session.add(user)
                await session.flush()
                uid = user.id
            provider = TopicMaterials(
                FixtureProvider(), WikimediaProvider(tmp_path / "media")
            )
            for topic in topics:
                job = await GenerationJobService().submit(topic.id, uid, uuid4().hex)
                ids = await GenerationService(provider, tmp_path / "media").generate(
                    job.job.id
                )
                assert len(ids) == 5
                async with get_session_factory()() as session:
                    repo = QuizRepository(session)
                    sources = SourceRepository(session)
                    for quiz in ids:
                        questions = await repo.list_questions(quiz)
                        assert len(questions) == 5
                        for question in questions:
                            links = await repo.list_sources(question.id)
                            assert links
                            for link in links:
                                row = await sources.get_by_id(link.source_id)
                                assert row and row.content == link.evidence
                                meta = row.source_metadata
                                assert meta["revision"] and meta["fingerprint"]
                                assert meta["origin"]["kind"] == "real"
                                assert meta["origin"]["dataset_id"] == topic.external_id
            before = {
                t.id: [s.id for s in await svc.list_sources(t.id)] for t in topics
            }
            await svc.refresh(source="offline")
            assert before == {
                t.id: [s.id for s in await svc.list_sources(t.id)] for t in topics
            }
            # Large live articles previously broke MySQL filesort. Insert an
            # older version last and check chronological order including ties.
            async with get_session_factory()() as session:
                repo = SourceRepository(session)
                tid = topics[0].id
                older = await repo.add(
                    SourceORM(
                        topic_id=tid,
                        type=SourceType.ARTICLE,
                        title="Snapshot",
                        url=topics[0].source_url,
                        source_metadata={"snapshot": "x" * 500_000},
                        status=SourceStatus.READY,
                        fetched_at=datetime(2001, 1, 1),
                    )
                )
                rows = await repo.list_for_topic(tid)
                assert [row.id for row in rows] == [older.id, *before[tid]]
                assert [(r.fetched_at, r.id) for r in rows] == sorted(
                    (r.fetched_at, r.id) for r in rows
                )
    finally:
        await close_database()
