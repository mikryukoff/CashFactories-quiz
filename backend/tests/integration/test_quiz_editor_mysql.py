import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from backend.app.application.security.bootstrap_admin import ensure_admin_user_from_env
from backend.app.application.services.generation_service import GenerationService
from backend.app.config import get_config
from backend.app.domain.models.quiz import QuestionSource
from backend.app.infrastructure.db.database import close_database, get_session_factory
from backend.app.infrastructure.db.models import GenerationJobORM, QuizORM, TopicORM
from backend.app.infrastructure.db.models.audit_log import AuditLogORM
from backend.app.infrastructure.db.models.gameplay import AttemptORM, AttemptQuestionORM
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from backend.app.infrastructure.repositories.audit_repository import AuditRepository
from backend.app.infrastructure.repositories.generation_job_repository import (
    GenerationJobRepository,
)
from backend.app.infrastructure.repositories.quiz_repository import QuizRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository
from backend.app.infrastructure.repositories.user_repository import UserRepository
from backend.app.main import create_app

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
    await ensure_admin_user_from_env()
    try:
        yield
    finally:
        await close_database()
        get_config.cache_clear()


async def create_package(
    tmp_path: Path, slug: str = "biography"
) -> tuple[int, tuple[int, ...]]:
    provider = FixtureProvider()
    bundle = await provider.load(f"synthetic:{slug}")
    now = datetime.now(UTC).replace(tzinfo=None)
    async with get_session_factory().begin() as session:
        users = UserRepository(session)
        admin = await users.get_by_username(
            get_config().security.bootstrap_admin_username
        )
        assert admin is not None
        topics = TopicRepository(session)
        topic = await topics.get_by_external_id(bundle.topic.id)
        if topic is None:
            topic = await topics.add(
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
        job = await GenerationJobRepository(session).add(
            GenerationJobORM(
                topic_id=topic.id,
                user_id=admin.id,
                request_id=uuid4().hex,
            )
        )
        topic_id, job_id = topic.id, job.id
    ids = await GenerationService(provider, tmp_path / "media").generate(job_id)
    return topic_id, ids


@pytest.fixture
async def admin_client() -> AsyncIterator[AsyncClient]:
    config = get_config().security
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        login = await client.post(
            "/auth/login",
            json={
                "username": config.bootstrap_admin_username,
                "password": config.bootstrap_admin_password,
            },
        )
        assert login.status_code == 200
        yield client


async def test_editor_can_list_and_inspect_generated_quizzes(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    topic_id, ids = await create_package(tmp_path)
    response = await admin_client.get(f"/api/topics/{topic_id}/quizzes")
    assert response.status_code == 200
    listed = [q for q in response.json() if q["id"] in ids]
    assert len(listed) == 5
    assert {item["variant"] for item in listed} == set(range(1, 6))
    assert all(item["status"] == "draft" and "questions" not in item for item in listed)
    images = 0
    for quiz_id in ids:
        response = await admin_client.get(f"/api/quizzes/{quiz_id}")
        assert response.status_code == 200
        quiz = response.json()
        assert quiz["topic_id"] == topic_id and len(quiz["questions"]) == 5
        for position, question in enumerate(quiz["questions"], 1):
            assert question["position"] == position
            assert not question["is_reviewed"] and question["revision"] == 1
            assert len(question["options"]) == 4
            assert sum(option["is_correct"] for option in question["options"]) == 1
            assert question["explanation"] and question["sources"]
            for link in question["sources"]:
                assert link["evidence"]
                assert link["source_id"] == link["source"]["id"]
                assert link["source"]["topic_id"] == topic_id
                assert link["source"]["url"]
            if question["type"] == "image_guess":
                images += 1
                image = question["image_source"]
                assert image["id"] == question["image_source_id"]
                assert image["author"] and image["license"]
                media = await admin_client.get(image["media_url"])
                assert media.status_code == 200
            else:
                assert question["image_source"] is None
    assert images == 3
    assert (await admin_client.get("/api/quizzes/2147483647")).status_code == 404
    assert (await admin_client.get("/api/topics/2147483647/quizzes")).status_code == 404


async def test_quiz_metadata_edit_checks_revision(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    _, ids = await create_package(tmp_path)
    url = f"/api/quizzes/{ids[0]}"
    before = (await admin_client.get(url)).json()
    assert before["revision"] == 1
    body = {
        "expected_revision": before["revision"],
        "title": "Новый заголовок",
        "description": "Новое описание",
    }
    response = await admin_client.patch(url, json=body)
    assert response.status_code == 200, response.text
    changed = response.json()
    assert (
        changed["title"] == body["title"]
        and changed["description"] == body["description"]
    )
    assert changed["revision"] == 2
    assert changed["questions"] == before["questions"]
    stale = await admin_client.patch(url, json=body)
    assert stale.status_code == 409
    assert stale.json()["error"] == "revision_conflict"
    assert stale.json()["details"]["current_revision"] == 2
    no_change = await admin_client.patch(
        url, json={"expected_revision": 2, "title": body["title"]}
    )
    assert no_change.json()["revision"] == 2


def option_input(question: dict) -> list[dict]:
    return [
        {key: option[key] for key in ("position", "text", "is_correct")}
        for option in question["options"]
    ]


def evidence_input(question: dict) -> list[dict]:
    return [
        {key: link[key] for key in ("source_id", "evidence")}
        for link in question["sources"]
    ]


async def test_question_edit_replaces_image_options_and_evidence_atomically(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    _, ids = await create_package(tmp_path, "culture")
    quizzes = [(await admin_client.get(f"/api/quizzes/{id}")).json() for id in ids]
    visual = [
        q for quiz in quizzes for q in quiz["questions"] if q["type"] == "image_guess"
    ]
    original, replacement = visual[:2]
    correct = next(o for o in original["options"] if o["is_correct"])
    async with get_session_factory().begin() as session:
        user = await UserRepository(session).get_by_username(
            get_config().security.bootstrap_admin_username
        )
        assert user is not None
        attempt = AttemptORM(quiz_id=original["quiz_id"], user_id=user.id)
        session.add(attempt)
        await session.flush()
        snapshot = AttemptQuestionORM(
            attempt_id=attempt.id,
            question_id=original["id"],
            question_revision=original["revision"],
            question_snapshot=original,
            difficulty=original["difficulty"],
            shown_position=1,
            selected_option_id=correct["id"],
            is_correct=True,
            answered_at=datetime.now(UTC).replace(tzinfo=None),
        )
        session.add(snapshot)
        await session.flush()
        snapshot_id = snapshot.id
    url = f"/api/questions/{original['id']}"
    body = {
        "expected_revision": original["revision"],
        "text": replacement["text"] + " (уточнение)",
        "explanation": replacement["explanation"],
        "difficulty": 1 if original["difficulty"] != 1 else 2,
        "image_source_id": replacement["image_source_id"],
        "options": option_input(replacement),
        "sources": evidence_input(replacement),
    }
    response = await admin_client.patch(url, json=body)
    assert response.status_code == 200, response.text
    changed = response.json()
    for key in ("text", "explanation", "difficulty", "image_source_id"):
        assert changed[key] == body[key]
    assert option_input(changed) == body["options"]
    assert evidence_input(changed) == body["sources"]
    assert changed["image_source"]["id"] == replacement["image_source_id"]
    assert changed["revision"] == original["revision"] + 1
    assert not changed["is_reviewed"]
    quiz = (await admin_client.get(f"/api/quizzes/{original['quiz_id']}")).json()
    assert quiz["revision"] == 2 and quiz["status"] == "draft"
    assert changed in quiz["questions"]
    stale = await admin_client.patch(url, json=body)
    assert stale.status_code == 409
    async with get_session_factory()() as session:
        snapshot = await session.get(AttemptQuestionORM, snapshot_id)
        assert snapshot is not None and snapshot.question_snapshot == original
        assert snapshot.selected_option_id == correct["id"]
        updated = await QuizRepository(session).list_options(original["id"])
        assert correct["id"] not in {option.id for option in updated}


async def test_concurrent_question_patches_have_one_winner(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    _, ids = await create_package(tmp_path, "cinema")
    quiz = (await admin_client.get(f"/api/quizzes/{ids[0]}")).json()
    question = next(q for q in quiz["questions"] if q["type"] == "multiple_choice")
    url = f"/api/questions/{question['id']}"
    results = await asyncio.gather(
        *(
            admin_client.patch(
                url, json={"expected_revision": question["revision"], "text": text}
            )
            for text in ("Формулировка А", "Формулировка Б")
        )
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = next(r.json() for r in results if r.status_code == 200)
    persisted = (await admin_client.get(f"/api/quizzes/{quiz['id']}")).json()
    assert winner in persisted["questions"]
    assert persisted["revision"] == quiz["revision"] + 1


async def test_invalid_question_patches_do_not_change_any_rows(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    _, ids = await create_package(tmp_path)
    quiz_url = f"/api/quizzes/{ids[0]}"
    before = (await admin_client.get(quiz_url)).json()
    question = next(q for q in before["questions"] if q["type"] == "multiple_choice")
    url = f"/api/questions/{question['id']}"
    other_topic, other_ids = await create_package(tmp_path, "cinema")
    other = (await admin_client.get(f"/api/quizzes/{other_ids[0]}")).json()
    foreign = other["questions"][0]["sources"][0]["source_id"]
    assert other_topic != before["topic_id"]
    duplicate_options = option_input(question)
    duplicate_options[1]["text"] = duplicate_options[0]["text"].upper()
    two_correct = option_input(question)
    for option in two_correct[:2]:
        option["is_correct"] = True
    invalid = [
        {"options": duplicate_options},
        {"options": two_correct},
        {"sources": [{"source_id": foreign, "evidence": "Чужая тема"}]},
        {"sources": [{"source_id": 2147483647, "evidence": "Источник отсутствует"}]},
        {"sources": evidence_input(question) * 2},
        {"type": "image_guess"},
        {"difficulty": 4},
        {"text": None},
        {"explanation": " "},
    ]
    for changes in invalid:
        response = await admin_client.patch(
            url, json={"expected_revision": question["revision"], **changes}
        )
        assert response.status_code == 422, response.text
    assert (await admin_client.get(quiz_url)).json() == before


async def test_question_edit_rollback_after_replacing_options(
    admin_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, ids = await create_package(tmp_path, "culture")
    quiz_url = f"/api/quizzes/{ids[0]}"
    before = (await admin_client.get(quiz_url)).json()
    question = next(q for q in before["questions"] if q["type"] == "multiple_choice")
    options = option_input(question)
    options[0]["text"] += " (уточнение)"
    sources = evidence_input(question)
    sources[0]["evidence"] += " (уточнение)"

    async def injected_failure(
        self: QuizRepository, question_id: int, sources: tuple[QuestionSource, ...]
    ) -> None:
        raise RuntimeError("injected source replacement failure")

    monkeypatch.setattr(QuizRepository, "replace_sources", injected_failure)
    async with AsyncClient(
        transport=ASGITransport(app=create_app(), raise_app_exceptions=False),
        base_url="http://test",
        cookies=admin_client.cookies,
    ) as client:
        response = await client.patch(
            f"/api/questions/{question['id']}",
            json={
                "expected_revision": question["revision"],
                "text": "Новая формулировка",
                "options": options,
                "sources": sources,
            },
        )
        assert response.status_code == 500
    assert (await admin_client.get(quiz_url)).json() == before


async def review_all(client: AsyncClient, quiz: dict) -> dict:
    for question in quiz["questions"]:
        response = await client.post(
            f"/api/questions/{question['id']}/review",
            json={"expected_revision": question["revision"]},
        )
        assert response.status_code == 200, response.text
        assert response.json()["is_reviewed"]
        assert response.json()["revision"] == question["revision"]
    return (await client.get(f"/api/quizzes/{quiz['id']}")).json()


async def quiz_with_image(client: AsyncClient, ids: tuple[int, ...]) -> dict:
    for quiz_id in ids:
        quiz = (await client.get(f"/api/quizzes/{quiz_id}")).json()
        if any(q["type"] == "image_guess" for q in quiz["questions"]):
            return quiz
    raise AssertionError("Expected a visual question")


async def test_review_publish_edit_and_republish(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    _, ids = await create_package(tmp_path)
    quiz = await quiz_with_image(admin_client, ids)
    url = f"/api/quizzes/{quiz['id']}/ready"
    premature = await admin_client.post(
        url, json={"expected_revision": quiz["revision"]}
    )
    assert premature.status_code == 409
    assert premature.json()["error"] == "quiz_not_ready"
    assert len(premature.json()["details"]["unreviewed_question_ids"]) == 5
    reviewed = await review_all(admin_client, quiz)
    assert (
        reviewed["status"] == "draft" and reviewed["revision"] == quiz["revision"] + 5
    )
    ready = await admin_client.post(
        url, json={"expected_revision": reviewed["revision"]}
    )
    assert ready.status_code == 200, ready.text
    published = ready.json()
    assert published["status"] == "ready"
    assert published["revision"] == reviewed["revision"] + 1
    assert all(q["is_reviewed"] for q in published["questions"])
    duplicate = await admin_client.post(
        url, json={"expected_revision": published["revision"]}
    )
    assert duplicate.json() == published
    question = published["questions"][0]
    qurl = f"/api/questions/{question['id']}"
    changed = await admin_client.patch(
        qurl,
        json={
            "expected_revision": question["revision"],
            "text": question["text"] + " (уточнение)",
        },
    )
    assert changed.status_code == 200
    assert not changed.json()["is_reviewed"]
    assert changed.json()["revision"] == question["revision"] + 1
    draft = (await admin_client.get(f"/api/quizzes/{quiz['id']}")).json()
    assert draft["status"] == "draft"
    assert sum(q["is_reviewed"] for q in draft["questions"]) == 4
    assert (
        await admin_client.post(url, json={"expected_revision": published["revision"]})
    ).status_code == 409
    assert (
        await admin_client.post(url, json={"expected_revision": draft["revision"]})
    ).json()["error"] == "quiz_not_ready"
    assert (
        await admin_client.post(
            qurl + "/review", json={"expected_revision": question["revision"]}
        )
    ).status_code == 409
    reviewed_again = await review_all(admin_client, draft)
    assert reviewed_again["revision"] == draft["revision"] + 1
    assert (
        await admin_client.post(
            url, json={"expected_revision": reviewed_again["revision"]}
        )
    ).json()["status"] == "ready"


@pytest.mark.parametrize("mechanic", ["multiple_choice", "image_guess"])
async def test_duplicate_questions_prevent_ready(
    admin_client: AsyncClient, tmp_path: Path, mechanic: str
) -> None:
    _, ids = await create_package(tmp_path)
    quiz = await quiz_with_image(admin_client, ids)
    original = next(q for q in quiz["questions"] if q["type"] == mechanic)
    target = next(
        q
        for q in quiz["questions"]
        if q["id"] != original["id"] and q["type"] == "multiple_choice"
    )
    changes = {
        "expected_revision": target["revision"],
        "text": original["text"].upper() + "?",
    }
    if mechanic == "image_guess":
        changes.update(
            {
                "type": "image_guess",
                "image_source_id": original["image_source_id"],
                "sources": evidence_input(original),
                "options": option_input(original),
            }
        )
    response = await admin_client.patch(f"/api/questions/{target['id']}", json=changes)
    assert response.status_code == 200
    reviewed = await review_all(
        admin_client, (await admin_client.get(f"/api/quizzes/{quiz['id']}")).json()
    )
    result = await admin_client.post(
        f"/api/quizzes/{quiz['id']}/ready",
        json={
            "expected_revision": reviewed["revision"],
        },
    )
    assert result.status_code == 422
    assert result.json()["message"] == "Duplicate questions in quiz"
    assert (await admin_client.get(f"/api/quizzes/{quiz['id']}")).json()[
        "status"
    ] == "draft"


async def test_ready_revalidates_missing_image_even_after_review(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    _, ids = await create_package(tmp_path, "cinema")
    quiz = await quiz_with_image(admin_client, ids)
    reviewed = await review_all(admin_client, quiz)
    image = next(
        q["image_source"] for q in reviewed["questions"] if q["type"] == "image_guess"
    )
    (tmp_path / "media" / image["media_path"]).unlink()
    response = await admin_client.post(
        f"/api/quizzes/{quiz['id']}/ready",
        json={
            "expected_revision": reviewed["revision"],
        },
    )
    assert response.status_code == 422
    assert "unavailable" in response.json()["message"]
    assert (await admin_client.get(f"/api/quizzes/{quiz['id']}")).json()[
        "status"
    ] == "draft"


async def test_review_rejects_legacy_question_with_empty_evidence(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    _, ids = await create_package(tmp_path)
    quiz = (await admin_client.get(f"/api/quizzes/{ids[0]}")).json()
    question = quiz["questions"][0]
    async with get_session_factory().begin() as session:
        links = await QuizRepository(session).list_sources(question["id"])
        links[0].evidence = ""
    response = await admin_client.post(
        f"/api/questions/{question['id']}/review",
        json={
            "expected_revision": question["revision"],
        },
    )
    assert response.status_code == 422
    after = (await admin_client.get(f"/api/quizzes/{quiz['id']}")).json()
    assert not after["questions"][0]["is_reviewed"]
    assert after["revision"] == quiz["revision"]


async def test_incomplete_quiz_cannot_be_published(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    topic_id, _ = await create_package(tmp_path)
    async with get_session_factory().begin() as session:
        user = await UserRepository(session).get_by_username(
            get_config().security.bootstrap_admin_username
        )
        assert user
        job = await GenerationJobRepository(session).add(
            GenerationJobORM(
                topic_id=topic_id,
                user_id=user.id,
                request_id=uuid4().hex,
            )
        )
        quiz = await QuizRepository(session).add(
            QuizORM(
                topic_id=topic_id,
                generation_job_id=job.id,
                title="Неполная",
                description="",
                variant=1,
            )
        )
        quiz_id = quiz.id
    response = await admin_client.post(
        f"/api/quizzes/{quiz_id}/ready", json={"expected_revision": 1}
    )
    assert response.status_code == 422
    assert (await admin_client.get(f"/api/quizzes/{quiz_id}")).json()[
        "status"
    ] == "draft"


async def test_editor_authorization_and_player_has_only_ready_summaries(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    topic_id, ids = await create_package(tmp_path)
    quiz = (await admin_client.get(f"/api/quizzes/{ids[0]}")).json()
    question = quiz["questions"][0]
    quiz_url = f"/api/quizzes/{quiz['id']}"
    question_url = f"/api/questions/{question['id']}"
    read_paths = [
        f"/api/topics/{topic_id}/quizzes",
        quiz_url,
        f"/api/topics/{topic_id}/sources",
    ]
    mutations = [
        (
            "PATCH",
            quiz_url,
            {"expected_revision": quiz["revision"], "title": "Изменение"},
        ),
        (
            "PATCH",
            question_url,
            {"expected_revision": question["revision"], "text": "Изменение?"},
        ),
        ("POST", question_url + "/review", {"expected_revision": question["revision"]}),
        ("POST", quiz_url + "/ready", {"expected_revision": quiz["revision"]}),
    ]
    app = create_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as anonymous:
        for path in read_paths:
            assert (await anonymous.get(path)).status_code == 401
        for method, path, body in mutations:
            assert (await anonymous.request(method, path, json=body)).status_code == 401
    created = await admin_client.post(
        "/admin/users",
        json={
            "username": uuid4().hex,
            "role": "user",
        },
    )
    assert created.status_code == 200
    account = created.json()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as player:
        temporary = await player.post(
            "/auth/login",
            json={
                "username": account["username"],
                "password": account["temporary_password"],
            },
        )
        assert temporary.status_code == 403
        password = "Fixture#123456"
        changed = await player.post(
            "/auth/change-password",
            json={
                "change_password_token": temporary.json()["change_password_token"],
                "new_password": password,
            },
        )
        assert changed.status_code == 200
        assert (
            await player.post(
                "/auth/login",
                json={
                    "username": account["username"],
                    "password": password,
                },
            )
        ).status_code == 200
        for method, path, body in mutations:
            assert (await player.request(method, path, json=body)).status_code == 403
        assert (await player.get(f"/api/topics/{topic_id}/sources")).status_code == 403
        assert (await player.get(quiz_url)).status_code == 404
        listed = (await player.get(f"/api/topics/{topic_id}/quizzes")).json()
        assert not (set(ids) & {item["id"] for item in listed})
        reviewed = await review_all(admin_client, quiz)
        ready = await admin_client.post(
            quiz_url + "/ready",
            json={
                "expected_revision": reviewed["revision"],
            },
        )
        assert ready.status_code == 200
        summary = await player.get(quiz_url)
        assert summary.status_code == 200
        assert summary.json()["status"] == "ready"
        assert set(summary.json()) == {
            "id",
            "topic_id",
            "title",
            "description",
            "variant",
            "status",
            "revision",
            "created_at",
            "updated_at",
        }
        listed = (await player.get(f"/api/topics/{topic_id}/quizzes")).json()
        assert {item["id"] for item in listed} & set(ids) == {quiz["id"]}
        assert all(
            item["status"] == "ready" and "questions" not in item for item in listed
        )
        assert (
            await player.post(
                quiz_url + "/ready",
                json={
                    "expected_revision": ready.json()["revision"],
                },
            )
        ).status_code == 403
    async with get_session_factory()() as session:
        events = await AuditRepository(session).list_recent(limit=1000)
        assert any(
            e.user_id == account["id"] and e.action == "access_denied" for e in events
        )


async def test_editor_audit_records_actor_revisions_and_changed_fields(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    _, ids = await create_package(tmp_path, "culture")
    quiz_url = f"/api/quizzes/{ids[0]}"
    quiz = (await admin_client.get(quiz_url)).json()
    marker = "Редакторский текст для теста аудита"
    updated = await admin_client.patch(
        quiz_url,
        json={
            "expected_revision": quiz["revision"],
            "title": marker,
        },
    )
    assert updated.status_code == 200
    question = updated.json()["questions"][0]
    changed = await admin_client.patch(
        f"/api/questions/{question['id']}",
        json={
            "expected_revision": question["revision"],
            "explanation": marker,
        },
    )
    assert changed.status_code == 200
    current = (await admin_client.get(quiz_url)).json()
    reviewed = await review_all(admin_client, current)
    ready = await admin_client.post(
        quiz_url + "/ready",
        json={
            "expected_revision": reviewed["revision"],
        },
    )
    assert ready.status_code == 200
    assert (
        await admin_client.post(
            quiz_url + "/ready",
            json={
                "expected_revision": ready.json()["revision"],
            },
        )
    ).status_code == 200
    async with get_session_factory()() as session:
        user = await UserRepository(session).get_by_username(
            get_config().security.bootstrap_admin_username
        )
        assert user
        events = await AuditRepository(session).list_recent(limit=1000)
        recorded = [
            event
            for event in reversed(events)
            if event.details.get("quiz_id") == quiz["id"]
        ]
        assert [event.action for event in recorded] == [
            "quiz_updated",
            "question_updated",
            *["question_reviewed"] * 5,
            "quiz_ready",
        ]
        assert {event.user_id for event in recorded} == {user.id}
        assert recorded[0].details["fields"] == ["title"]
        assert recorded[1].details["fields"] == ["explanation"]
        assert recorded[1].details["previous_revision"] == question["revision"]
        assert recorded[1].details["revision"] == changed.json()["revision"]
        assert recorded[-1].details["status"] == "ready"
        assert len(recorded[-1].details["question_revisions"]) == 5
        assert all(marker not in str(event.details) for event in recorded)


async def test_audit_failure_rolls_back_editor_change(
    admin_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, ids = await create_package(tmp_path, "cinema")
    quiz_url = f"/api/quizzes/{ids[0]}"
    before = (await admin_client.get(quiz_url)).json()
    question = next(q for q in before["questions"] if q["type"] == "multiple_choice")
    original = AuditRepository.create

    async def failed_audit(
        self: AuditRepository,
        *,
        user_id: int | None,
        action: str,
        details: dict | None = None,
    ) -> AuditLogORM:
        if action == "question_updated":
            raise RuntimeError("injected audit failure")
        return await original(self, user_id=user_id, action=action, details=details)

    monkeypatch.setattr(AuditRepository, "create", failed_audit)
    options = option_input(question)
    options[0]["text"] += " (изменено)"
    async with AsyncClient(
        transport=ASGITransport(app=create_app(), raise_app_exceptions=False),
        base_url="http://test",
        cookies=admin_client.cookies,
    ) as client:
        response = await client.patch(
            f"/api/questions/{question['id']}",
            json={
                "expected_revision": question["revision"],
                "options": options,
            },
        )
        assert response.status_code == 500
    assert (await admin_client.get(quiz_url)).json() == before


async def test_concurrent_publication_and_edit_cannot_leave_stale_ready(
    admin_client: AsyncClient, tmp_path: Path
) -> None:
    _, ids = await create_package(tmp_path)
    quiz_url = f"/api/quizzes/{ids[0]}"
    quiz = await review_all(admin_client, (await admin_client.get(quiz_url)).json())
    question = quiz["questions"][0]
    published, updated = await asyncio.gather(
        admin_client.post(
            quiz_url + "/ready", json={"expected_revision": quiz["revision"]}
        ),
        admin_client.patch(
            f"/api/questions/{question['id']}",
            json={
                "expected_revision": question["revision"],
                "text": question["text"] + " (уточнение)",
            },
        ),
    )
    assert published.status_code in (200, 409)
    assert updated.status_code == 200
    actual = (await admin_client.get(quiz_url)).json()
    assert actual["status"] == "draft"
    assert not actual["questions"][0]["is_reviewed"]
    assert actual["questions"][0]["revision"] == question["revision"] + 1
