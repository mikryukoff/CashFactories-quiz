import asyncio
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from backend.app.application.security.bootstrap_admin import ensure_admin_user_from_env
from backend.app.application.services.generation_service import GenerationService
from backend.app.config import get_config
from backend.app.domain.enums import GenerationStage
from backend.app.domain.models.generation_materials import MaterialsBundle
from backend.app.infrastructure.db.database import (
    close_database,
    get_engine,
    get_session_factory,
)
from backend.app.infrastructure.db.models import TopicORM
from backend.app.infrastructure.db.models.catalog import QuestionOptionORM
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from backend.app.infrastructure.repositories.generation_job_repository import (
    GenerationJobRepository,
)
from backend.app.infrastructure.repositories.quiz_repository import QuizRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository
from backend.app.main import create_app
from backend.app.shared.logging_config import get_structured_logger

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("COMMON_TEST_PASSWORD"),
        reason="Requires disposable common_test database",
    ),
]


@pytest.fixture(autouse=True)
async def isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[None]:
    monkeypatch.setenv("DATA_BASE_PATH", str(tmp_path))
    monkeypatch.setenv("LOGS_OUTPUT_PATH", str(tmp_path / "logs"))
    get_config.cache_clear()
    db = get_config().database
    assert (db.host, db.db_name, db.user) == ("127.0.0.1", "common_test", "common_test")
    assert db.db_port not in (3306, 3317)
    try:
        yield
    finally:
        await close_database()
        get_config.cache_clear()


async def topic_id(slug: str = "biography") -> int:
    bundle = await FixtureProvider().load(f"synthetic:{slug}")
    now = datetime.now(UTC).replace(tzinfo=None)
    async with get_session_factory().begin() as session:
        repo = TopicRepository(session)
        existing = await repo.get_by_external_id(bundle.topic.id)
        if existing is not None:
            return existing.id
        topic = await repo.add(
            TopicORM(
                external_id=bundle.topic.id,
                title=bundle.topic.title,
                description=bundle.topic.description,
                category=bundle.topic.category,
                source_url=bundle.topic.id,
                popularity_value=0,
                popularity_rank=1,
                popularity_date=now.date(),
                fetched_at=now,
            )
        )
        return topic.id


async def login(client: AsyncClient) -> None:
    security = get_config().security
    response = await client.post(
        "/auth/login",
        json={
            "username": security.bootstrap_admin_username,
            "password": security.bootstrap_admin_password,
        },
    )
    assert response.status_code == 200


async def wait_status(client: AsyncClient, job_id: int, expected: str) -> dict:
    async with asyncio.timeout(15):
        while True:
            response = await client.get(f"/api/generation/{job_id}")
            assert response.status_code == 200
            result = response.json()
            if result["status"] == expected:
                return result
            assert result["status"] not in ("completed", "failed"), result
            await asyncio.sleep(0.05)


async def test_durable_job_api_does_not_wait_for_materials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    stages = []
    original_advance = GenerationService._advance

    async def capture_advance(
        self: GenerationService,
        job_id: int,
        attempt: int | None,
        stage: GenerationStage,
    ) -> None:
        await original_advance(self, job_id, attempt, stage)
        async with get_session_factory()() as session:
            job = await GenerationJobRepository(session).get_by_id(job_id)
            assert job is not None
            stages.append((job.stage, job.progress))

    monkeypatch.setattr(GenerationService, "_advance", capture_advance)

    class BlockingProvider(FixtureProvider):
        async def load(self, topic_id: str) -> MaterialsBundle:
            entered.set()
            await release.wait()
            return await super().load(topic_id)

    topic = await topic_id()
    monkeypatch.setattr("backend.app.main.FixtureProvider", BlockingProvider)
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            await login(client)
            request_id = uuid4().hex
            response = await asyncio.wait_for(
                client.post(
                    f"/api/topics/{topic}/generate", json={"request_id": request_id}
                ),
                timeout=3,
            )
            assert response.status_code == 202
            pending = response.json()
            assert pending["status"] == "pending" and pending["progress"] == 0
            job_id = pending["id"]
            await asyncio.wait_for(entered.wait(), 5)
            assert get_engine().pool.checkedout() == 0
            running = await wait_status(client, job_id, "running")
            assert running["stage"] == "fetching_sources" and running["progress"] == 5
            assert running["quizzes"] == []
            release.set()
            completed = await wait_status(client, job_id, "completed")
            assert completed["progress"] == 100
            assert completed["stage"] == "saving_results"
            assert completed["started_at"] and completed["finished_at"]
            assert len(completed["quizzes"]) == 5
            assert all(q["status"] == "draft" for q in completed["quizzes"])
            assert stages == list(
                zip(GenerationStage, (5, 20, 35, 55, 75, 90), strict=True)
            )
            async with get_session_factory()() as session:
                job = await GenerationJobRepository(session).get_by_id(job_id)
                assert job and job.status == "completed"
                repo = QuizRepository(session)
                for quiz in await repo.list_for_job(job_id):
                    assert len(await repo.list_questions(quiz.id)) == 5


async def test_generation_endpoints_require_authentication() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        assert (
            await client.post(
                "/api/topics/1/generate", json={"request_id": uuid4().hex}
            )
        ).status_code == 401
        assert (await client.get("/api/generation/1")).status_code == 401
        assert (await client.post("/api/generation/1/retry")).status_code == 401


async def test_concurrent_submissions_and_pending_survive_app_restart() -> None:
    await ensure_admin_user_from_env()
    topic = await topic_id("culture")
    another_topic = await topic_id("cinema")
    request_id = uuid4().hex
    url = f"/api/topics/{topic}/generate"
    app = create_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await login(client)
        responses = await asyncio.gather(
            *(client.post(url, json={"request_id": request_id}) for _ in range(8))
        )
        assert all(response.status_code == 202 for response in responses)
        ids = {response.json()["id"] for response in responses}
        assert len(ids) == 1
        job_id = ids.pop()
        assert all(response.json()["status"] == "pending" for response in responses)
        conflict = await client.post(
            f"/api/topics/{another_topic}/generate", json={"request_id": request_id}
        )
        assert conflict.status_code == 409
    await close_database()
    restarted = create_app()
    async with restarted.router.lifespan_context(restarted):
        async with AsyncClient(
            transport=ASGITransport(app=restarted), base_url="http://test"
        ) as client:
            await login(client)
            completed = await wait_status(client, job_id, "completed")
            duplicate = await client.post(url, json={"request_id": request_id})
            assert duplicate.json() == completed
            assert len(completed["quizzes"]) == 5


async def test_interrupted_running_job_can_be_retried_after_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    class InterruptedProvider(FixtureProvider):
        async def load(self, topic_id: str) -> MaterialsBundle:
            entered.set()
            await release.wait()
            return await super().load(topic_id)

    topic = await topic_id("cinema")
    monkeypatch.setattr("backend.app.main.FixtureProvider", InterruptedProvider)
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            await login(client)
            job = (
                await client.post(
                    f"/api/topics/{topic}/generate", json={"request_id": uuid4().hex}
                )
            ).json()
            await asyncio.wait_for(entered.wait(), 5)
            await wait_status(client, job["id"], "running")
    monkeypatch.setattr("backend.app.main.FixtureProvider", FixtureProvider)
    restarted = create_app()
    async with restarted.router.lifespan_context(restarted):
        async with AsyncClient(
            transport=ASGITransport(app=restarted), base_url="http://test"
        ) as client:
            await login(client)
            failed = await wait_status(client, job["id"], "failed")
            assert "restart" in failed["error_message"]
            assert failed["quizzes"] == []
            url = f"/api/generation/{job['id']}/retry"
            retries = await asyncio.gather(
                *(client.post(url, json={"expected_retry_count": 0}) for _ in range(4))
            )
            assert all(response.status_code == 202 for response in retries)
            assert all(response.json()["retry_count"] == 1 for response in retries)
            completed = await wait_status(client, job["id"], "completed")
            assert len(completed["quizzes"]) == 5
            assert completed["retry_count"] == 1 and completed["error_message"] is None
            assert (
                await client.post(url, json={"expected_retry_count": 0})
            ).json() == completed


async def test_worker_rolls_back_and_persists_failed_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    topic = await topic_id("biography")
    original = QuizRepository.add_option
    calls = 0

    async def interrupted_save(
        self: QuizRepository, option: QuestionOptionORM
    ) -> QuestionOptionORM:
        nonlocal calls
        row = await original(self, option)
        calls += 1
        if calls == 22:
            raise RuntimeError("untrusted internal exception text")
        return row

    monkeypatch.setattr(QuizRepository, "add_option", interrupted_save)
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            await login(client)
            job = (
                await client.post(
                    f"/api/topics/{topic}/generate", json={"request_id": uuid4().hex}
                )
            ).json()
            failed = await wait_status(client, job["id"], "failed")
            assert calls == 22
            assert failed["stage"] == "saving_results" and failed["progress"] == 90
            assert "untrusted" not in failed["error_message"]
            async with get_session_factory()() as session:
                assert not await QuizRepository(session).list_for_job(job["id"])
            url = f"/api/generation/{job['id']}/retry"
            assert (await client.post(url)).status_code == 422
            assert (await client.post(url, json={})).status_code == 422
            calls = 0
            response = await client.post(url, json={"expected_retry_count": 0})
            assert response.status_code == 202 and response.json()["retry_count"] == 1
            failed_again = await wait_status(client, job["id"], "failed")
            assert failed_again["retry_count"] == 1
            for params in (
                {"expected_retry_count": 0},
                {"expected_retry_count": 0, "generator_type": "llm"},
            ):
                assert (await client.post(url, json=params)).json() == failed_again
            assert (
                await client.post(url, json={"expected_retry_count": 2})
            ).status_code == 409
            monkeypatch.setattr(QuizRepository, "add_option", original)
            response = await client.post(url, json={"expected_retry_count": 1})
            assert response.status_code == 202 and response.json()["retry_count"] == 2
            completed = await wait_status(client, job["id"], "completed")
            assert len(completed["quizzes"]) == 5


async def test_offline_api_flow_when_llm_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject_network(request: httpx.Request) -> httpx.Response:
        pytest.fail("Offline generation made an external HTTP request")

    monkeypatch.setattr(
        "backend.app.main.create_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(reject_network)),
    )
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            await login(client)
            refresh = await client.post("/api/topics/refresh?source=synthetic")
            assert refresh.status_code == 200
            topics = refresh.json()
            assert len(topics) == 3
            assert all(
                t["popularity_source"] == "synthetic fixture (offline)" for t in topics
            )
            listed = (await client.get("/api/topics?source=synthetic")).json()
            assert {t["id"] for t in listed} == {t["id"] for t in topics}
            real = (await client.get("/api/topics")).json()
            assert not any(t["external_id"].startswith("synthetic:") for t in real)
            repeated = (
                await client.post("/api/topics/refresh?source=synthetic")
            ).json()
            assert {t["id"] for t in repeated} == {t["id"] for t in topics}
            ids = []
            for topic in topics:
                materials = (
                    await client.get(f"/api/topics/{topic['id']}/sources")
                ).json()
                assert materials
                assert all(
                    s["source_metadata"]["origin"]["kind"] == "synthetic"
                    for s in materials
                )
                assert len({s["id"] for s in materials}) == len(materials)
                response = await client.post(
                    f"/api/topics/{topic['id']}/generate",
                    json={"request_id": uuid4().hex, "generator_type": "llm"},
                )
                assert response.status_code == 202
                assert response.json()["generator_type"] == "rules"
                ids.append(response.json()["id"])
            for job_id in ids:
                result = await wait_status(client, job_id, "completed")
                assert result["generator_type"] == "rules"
                assert len(result["quizzes"]) == 5
                async with get_session_factory()() as session:
                    repository = QuizRepository(session)
                    questions = [
                        question
                        for quiz in await repository.list_for_job(job_id)
                        for question in await repository.list_questions(quiz.id)
                    ]
                    assert len(questions) == 25
                    assert {q.type.value for q in questions} == {
                        "multiple_choice",
                        "image_guess",
                    }


async def test_llm_api_success_and_invalid_response_retry_with_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_ENABLED", "true")
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.example.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "mock-model")
    monkeypatch.setenv("LLM_API_KEY", "mock-private-key")
    get_config.cache_clear()
    calls = 0
    chosen: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.host == "llm.example.invalid"
        assert request.headers["Authorization"] == "Bearer mock-private-key"
        payload = json.loads(request.content)
        data = json.loads(payload["messages"][1]["content"])
        candidates = data["candidates"]
        visual = [c for c in candidates if c["type"] == "image_guess"]
        texts = [c for c in candidates if c["type"] == "multiple_choice"]
        selected = [
            *visual[:1],
            *texts[-22:-18],
            *visual[1:2],
            *texts[-18:-14],
            *visual[2:3],
            *texts[-14:-10],
            *texts[-10:],
        ]
        assert len(selected) == 25
        questions = [
            {
                key: item[key]
                for key in ("question_id", "correct_option_id", "evidence_ids")
            }
            for item in selected
        ]
        if calls == 1:
            chosen.extend(c["question"] for c in selected)
        else:
            questions[0]["evidence_ids"] = ["untrusted-provider-message"]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "quizzes": [
                                        {"questions": questions[i : i + 5]}
                                        for i in range(0, 25, 5)
                                    ]
                                }
                            )
                        },
                    }
                ]
            },
        )

    monkeypatch.setattr(
        "backend.app.main.create_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    topic = await topic_id("culture")
    app = create_app()
    async with app.router.lifespan_context(app):
        logger = get_structured_logger().logger
        events = []
        sink = logger.add(lambda message: events.append(str(message.record)))
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                await login(client)
                url = f"/api/topics/{topic}/generate"
                first = await client.post(
                    url, json={"request_id": uuid4().hex, "generator_type": "llm"}
                )
                assert first.status_code == 202
                completed = await wait_status(client, first.json()["id"], "completed")
                assert completed["generator_type"] == "llm"
                async with get_session_factory()() as session:
                    repository = QuizRepository(session)
                    stored = [
                        question.text
                        for quiz in await repository.list_for_job(completed["id"])
                        for question in await repository.list_questions(quiz.id)
                    ]
                    assert stored == chosen
                second = await client.post(
                    url, json={"request_id": uuid4().hex, "generator_type": "llm"}
                )
                assert second.status_code == 202
                job_id = second.json()["id"]
                failed = await wait_status(client, job_id, "failed")
                assert failed["stage"] == "generating_questions"
                assert "unsupported evidence" in failed["error_message"]
                assert "Retry with rules" in failed["error_message"]
                assert failed["quizzes"] == []
                async with get_session_factory()() as session:
                    assert not await QuizRepository(session).list_for_job(job_id)
                retry = await client.post(
                    f"/api/generation/{job_id}/retry",
                    json={"generator_type": "rules", "expected_retry_count": 0},
                )
                assert retry.status_code == 202
                final = await wait_status(client, job_id, "completed")
                assert final["generator_type"] == "rules" and final["retry_count"] == 1
                assert len(final["quizzes"]) == 5
                assert calls == 2
                assert "mock-private-key" not in str(events)
                assert "untrusted-provider-message" not in str(events)
                assert "untrusted-provider-message" not in str(failed)
        finally:
            logger.remove(sink)


async def test_generation_access_is_limited_to_editor_and_owner() -> None:
    topic = await topic_id()
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as admin:
            await login(admin)
            request_id = uuid4().hex
            url = f"/api/topics/{topic}/generate"
            submitted = await admin.post(url, json={"request_id": request_id})
            assert submitted.status_code == 202
            job_id = submitted.json()["id"]
            await wait_status(admin, job_id, "completed")
            for role, status_code in (("user", 403), ("admin", 404)):
                created = await admin.post(
                    "/admin/users",
                    json={
                        "username": uuid4().hex,
                        "role": role,
                    },
                )
                assert created.status_code in (200, 201)
                account = created.json()
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as other:
                    temporary = await other.post(
                        "/auth/login",
                        json={
                            "username": account["username"],
                            "password": account["temporary_password"],
                        },
                    )
                    assert temporary.status_code == 403
                    password = "Fixture#123456"
                    changed = await other.post(
                        "/auth/change-password",
                        json={
                            "change_password_token": temporary.json()[
                                "change_password_token"
                            ],
                            "new_password": password,
                        },
                    )
                    assert changed.status_code == 200
                    assert (
                        await other.post(
                            "/auth/login",
                            json={
                                "username": account["username"],
                                "password": password,
                            },
                        )
                    ).status_code == 200
                    assert (
                        await other.get(f"/api/generation/{job_id}")
                    ).status_code == status_code
                    assert (
                        await other.post(
                            f"/api/generation/{job_id}/retry",
                            json={"expected_retry_count": 0},
                        )
                    ).status_code == status_code
                    reused = await other.post(url, json={"request_id": request_id})
                    assert reused.status_code == (403 if role == "user" else 409)
