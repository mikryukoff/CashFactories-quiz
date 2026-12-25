import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import func, select

from backend.app.infrastructure.db.database import get_session_factory
from backend.app.infrastructure.db.models.gameplay import (
    AdaptationEventORM,
    AdaptationProfileORM,
    AttemptORM,
    AttemptQuestionORM,
)
from backend.app.infrastructure.repositories.attempt_repository import AttemptRepository
from backend.app.infrastructure.repositories.source_repository import SourceRepository
from backend.app.main import create_app
from backend.tests.integration.test_generation_jobs_mysql import (
    isolated as isolated,
)
from backend.tests.integration.test_generation_jobs_mysql import (
    login,
    topic_id,
    wait_status,
)
from backend.tests.integration.test_quiz_editor_mysql import review_all

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("COMMON_TEST_PASSWORD"), reason="Requires disposable MySQL"
    ),
]


@dataclass
class Game:
    admin: AsyncClient
    player: AsyncClient
    other: AsyncClient
    quizzes: list[dict]


async def create_player(admin: AsyncClient, player: AsyncClient) -> None:
    created = await admin.post(
        "/admin/users", json={"username": uuid4().hex, "role": "user"}
    )
    assert created.status_code == 200
    account = created.json()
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


@pytest.fixture
async def game(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Game]:
    original_send = httpx.AsyncClient.send

    async def offline_send(
        self: httpx.AsyncClient, req: httpx.Request, **kwargs: object
    ) -> httpx.Response:
        assert req.url.host == "test", "Fixture gameplay made an external HTTP request"
        return await original_send(self, req, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", offline_send)
    app = create_app()
    async with app.router.lifespan_context(app), AsyncExitStack() as stack:
        admin, player, other = [
            await stack.enter_async_context(
                AsyncClient(
                    transport=ASGITransport(app=app, raise_app_exceptions=False),
                    base_url="http://test",
                )
            )
            for _ in range(3)
        ]
        await login(admin)
        await create_player(admin, player)
        await create_player(admin, other)
        topic = await topic_id(getattr(request, "param", "biography"))
        submitted = await admin.post(
            f"/api/topics/{topic}/generate", json={"request_id": uuid4().hex}
        )
        assert submitted.status_code == 202
        job = await wait_status(admin, submitted.json()["id"], "completed")
        quizzes = [
            (await admin.get(f"/api/quizzes/{q['id']}")).json() for q in job["quizzes"]
        ]
        yield Game(admin, player, other, quizzes)


async def publish(admin: AsyncClient, quiz: dict) -> dict:
    reviewed = await review_all(admin, quiz)
    response = await admin.post(
        f"/api/quizzes/{quiz['id']}/ready",
        json={"expected_revision": reviewed["revision"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def start(client: AsyncClient, quiz: dict, *, preview: bool = False) -> dict:
    response = await client.post(
        f"/api/quizzes/{quiz['id']}/attempts",
        json={"request_id": str(uuid4()), "preview": preview},
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"].startswith("no-store")
    return response.json()


async def saved(attempt_id: int) -> tuple[AttemptORM, list[AttemptQuestionORM]]:
    async with get_session_factory()() as session:
        repository = AttemptRepository(session)
        attempt = await repository.get_by_id(attempt_id)
        assert attempt is not None
        return attempt, await repository.list_questions(attempt_id)


async def counters() -> tuple[int, ...]:
    async with get_session_factory()() as session:
        return tuple(
            [
                int(await session.scalar(select(func.count()).select_from(model)) or 0)
                for model in (
                    AttemptORM,
                    AttemptQuestionORM,
                    AdaptationProfileORM,
                    AdaptationEventORM,
                )
            ]
        )


async def test_publication_and_start_share_image_license_rule(game: Game) -> None:
    quiz = next(
        q
        for q in game.quizzes
        if any(item["image_source_id"] for item in q["questions"])
    )
    reviewed = await review_all(game.admin, quiz)
    image_id = next(
        q["image_source_id"] for q in quiz["questions"] if q["image_source_id"]
    )
    url = f"/api/quizzes/{quiz['id']}"
    body = {"expected_revision": reviewed["revision"]}

    async def set_license(value: str) -> None:
        async with get_session_factory().begin() as session:
            image = await SourceRepository(session).get_by_id(image_id)
            assert image
            image.license = value

    try:
        await set_license("CC BY-SA 4.0")
        rejected = await game.admin.post(url + "/ready", json=body)
        assert rejected.status_code == 422
        assert rejected.json()["error"] == "quiz_validation_error"
        assert (await game.admin.get(url)).json()["status"] == "draft"
        await set_license("CC0 1.0")
        assert (await game.admin.post(url + "/ready", json=body)).status_code == 200
        await set_license("CC BY-SA 4.0")
        before = await counters()
        response = await game.player.post(
            url + "/attempts", json={"request_id": str(uuid4())}
        )
        assert response.status_code == 422
        assert await counters() == before
    finally:
        await set_license("CC0 1.0")


async def test_start_snapshot_preview_roles_and_history(game: Game) -> None:
    quiz = game.quizzes[0]
    before = await counters()
    url = f"/api/quizzes/{quiz['id']}/attempts"
    body = {"request_id": str(uuid4())}
    assert (await game.player.post(url, json=body)).status_code == 409
    assert (
        await game.player.post(url, json={**body, "preview": True})
    ).status_code == 403
    assert (await game.player.post(url, json={**body, "user_id": 1})).status_code == 422
    assert (
        await game.player.post("/api/quizzes/2147483647/attempts", json=body)
    ).status_code == 404
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as anonymous:
        assert (await anonymous.post(url, json=body)).status_code == 401
    assert await counters() == before
    preview = await start(game.admin, quiz, preview=True)
    assert preview["preview"] and preview["status"] == "active"
    assert (await game.admin.get(f"/api/quizzes/{quiz['id']}")).json() == quiz
    ready = await publish(game.admin, quiz)
    attempt = await start(game.player, ready)
    assert set(attempt) == {
        "id",
        "quiz_id",
        "status",
        "preview",
        "score",
        "max_score",
        "total_questions",
        "answered_questions",
        "started_at",
    }
    assert (
        attempt["score"],
        attempt["max_score"],
        attempt["total_questions"],
        attempt["answered_questions"],
    ) == (0, 5, 5, 0)
    row, questions = await saved(attempt["id"])
    assert row.completed_at is None and row.quiz_title == ready["title"]
    assert row.quiz_revision == ready["revision"] and row.topic_id == ready["topic_id"]
    assert len(questions) == 5
    snapshots = [q.question_snapshot for q in questions]
    for q, source, snapshot in zip(
        questions, ready["questions"], snapshots, strict=True
    ):
        assert q.question_revision == source["revision"]
        assert (
            q.shown_position
            is q.answered_at
            is q.selected_option_id
            is q.is_correct
            is None
        )
        assert snapshot["version"] == 1 and snapshot["text"] == source["text"]
        assert snapshot["position"] == source["position"]
        assert snapshot["correct_option_id"] == next(
            o["id"] for o in source["options"] if o["is_correct"]
        )
        assert snapshot["sources"] and len(snapshot["options"]) == 4
        assert bool(snapshot["image"]) == (source["type"] == "image_guess")
    admin_attempt = await start(game.admin, ready)
    assert not admin_attempt["preview"]
    changed = await game.admin.patch(
        f"/api/questions/{ready['questions'][0]['id']}",
        json={
            "expected_revision": ready["questions"][0]["revision"],
            "text": "Edited?",
        },
    )
    assert changed.status_code == 200
    assert [q.question_snapshot for q in (await saved(row.id))[1]] == snapshots
    assert await counters() == (before[0] + 3, before[1] + 15, *before[2:])


async def test_start_idempotency_and_concurrent_edit(game: Game) -> None:
    quiz = await publish(game.admin, game.quizzes[0])
    url = f"/api/quizzes/{quiz['id']}/attempts"
    body = {"request_id": str(uuid4())}
    before = await counters()
    responses = await asyncio.gather(
        *(game.player.post(url, json=body) for _ in range(3))
    )
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert len({r.json()["id"] for r in responses}) == 1
    assert await counters() == (before[0] + 1, before[1] + 5, *before[2:])
    assert (
        await game.player.post(
            f"/api/quizzes/{game.quizzes[1]['id']}/attempts", json=body
        )
    ).status_code == 409
    # Distinct quiz locks do not serialize an incompatible reuse of the same
    # user/action key. The unique constraint must handle this race as well.
    other_ready = [await publish(game.admin, item) for item in game.quizzes[1:3]]
    shared_key = {"request_id": str(uuid4())}
    conflicting = await asyncio.gather(
        *(
            game.player.post(f"/api/quizzes/{item['id']}/attempts", json=shared_key)
            for item in [quiz, *other_ready]
        )
    )
    assert sorted(r.status_code for r in conflicting) == [200, 409, 409], [
        r.text for r in conflicting
    ]
    assert await counters() == (before[0] + 2, before[1] + 10, *before[2:])
    question = quiz["questions"][0]
    created, changed = await asyncio.gather(
        game.player.post(url, json={"request_id": str(uuid4())}),
        game.admin.patch(
            f"/api/questions/{question['id']}",
            json={
                "expected_revision": question["revision"],
                "text": "Concurrent edit?",
            },
        ),
    )
    assert changed.status_code == 200
    assert created.status_code in (200, 409), created.text
    if created.status_code == 200:
        row, questions = await saved(created.json()["id"])
        assert row.quiz_revision == quiz["revision"]
        assert questions[0].question_snapshot["text"] == question["text"]
    assert (await game.player.post(url, json=body)).json() == responses[0].json()


async def test_start_atomic_rollback_and_corrupt_quiz(
    game: Game, monkeypatch: pytest.MonkeyPatch
) -> None:
    quiz = await publish(game.admin, game.quizzes[0])
    before = await counters()
    original = AttemptRepository.add_question
    count = 0

    async def fail_partial(
        self: AttemptRepository, row: AttemptQuestionORM
    ) -> AttemptQuestionORM:
        nonlocal count
        result = await original(self, row)
        count += 1
        if count == 3:
            raise RuntimeError("Injected write failure")
        return result

    monkeypatch.setattr(AttemptRepository, "add_question", fail_partial)
    url = f"/api/quizzes/{quiz['id']}/attempts"
    body = {"request_id": str(uuid4())}
    assert (await game.player.post(url, json=body)).status_code == 500
    assert count == 3 and await counters() == before
    monkeypatch.setattr(AttemptRepository, "add_question", original)
    from backend.app.infrastructure.repositories.quiz_repository import QuizRepository

    async with get_session_factory().begin() as session:
        options = await QuizRepository(session).list_options(quiz["questions"][0]["id"])
        options[0].is_correct = options[1].is_correct = True
    assert (await game.player.post(url, json=body)).status_code == 422
    assert await counters() == before


async def test_next_repeats_and_restricts_ownership(game: Game) -> None:
    quiz = await publish(game.admin, game.quizzes[0])
    attempt = await start(game.player, quiz)
    base = f"/api/attempts/{attempt['id']}"
    replies = await asyncio.gather(*(game.player.get(base + "/next") for _ in range(4)))
    assert all(r.status_code == 200 for r in replies)
    current = replies[0].json()
    assert all(r.json() == current for r in replies)
    assert replies[0].headers["cache-control"].startswith("no-store")
    assert set(current) == {
        "status",
        "attempt_id",
        "attempt_question_id",
        "position",
        "total_questions",
        "answered_questions",
        "score",
        "max_score",
        "text",
        "mechanic",
        "difficulty",
        "options",
        "image_url",
    }
    assert current["position"] == 1 and current["score"] == 0
    assert all(set(o) == {"id", "text"} for o in current["options"])
    _, questions = await saved(attempt["id"])
    assert issued_row(questions, current).shown_position == 1
    assert sum(q.shown_position is None for q in questions) == 4
    assert [q.answered_at for q in questions] == [None] * 5
    for client in (game.admin, game.other):
        assert (await client.get(base + "/next")).status_code == 404
    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="http://test",
        cookies=game.player.cookies,
    ) as new_app:
        assert (await new_app.get(base + "/next")).json() == current


async def test_next_image_private_and_missing_file(game: Game, tmp_path: Path) -> None:
    quiz = next(
        q
        for q in game.quizzes
        if any(item["type"] == "image_guess" for item in q["questions"])
    )
    quiz = await publish(game.admin, quiz)
    attempt = await start(game.player, quiz)
    base = f"/api/attempts/{attempt['id']}"
    _, questions = await saved(attempt["id"])
    for q in questions:
        assert (
            await game.player.get(f"{base}/questions/{q.id}/image")
        ).status_code == 404
    for _ in questions:
        current = await next_view(game.player, attempt["id"])
        q = issued_row(questions, current)
        snapshot = q.question_snapshot
        if snapshot["image"]:
            image_question_id = q.id
            media_path = snapshot["image"]["media_path"]
            break
        await respond(
            game.player, attempt["id"], current, snapshot["correct_option_id"]
        )
    image_url = f"{base}/questions/{image_question_id}/image"
    current = (await game.player.get(base + "/next")).json()
    assert current["image_url"] == image_url and current["mechanic"] == "image_guess"
    assert media_path not in str(current)
    response = await game.player.get(image_url)
    assert (
        response.status_code == 200 and response.headers["content-type"] == "image/png"
    )
    assert response.headers["cache-control"].startswith("no-store")
    assert "content-disposition" not in response.headers
    with Image.open(BytesIO(response.content)) as image:
        assert not image.info and not image.getexif()
    for client in (game.other, game.admin):
        assert (await client.get(image_url)).status_code == 404
    other = await start(game.player, quiz)
    assert (
        await game.player.get(image_url.replace(base, f"/api/attempts/{other['id']}"))
    ).status_code == 404
    assert (
        await game.player.get(base + "/questions/%2e%2e%2fsecret/image")
    ).status_code in (404, 422)
    before = await saved(attempt["id"])
    (tmp_path / "media" / media_path).unlink()
    assert (await game.player.get(image_url)).status_code == 503
    assert (await game.player.get(base + "/next")).status_code == 503
    after = await saved(attempt["id"])
    assert before[0].score == after[0].score
    assert [q.answered_at for q in before[1]] == [q.answered_at for q in after[1]]


async def next_view(client: AsyncClient, attempt_id: int) -> dict:
    response = await client.get(f"/api/attempts/{attempt_id}/next")
    assert response.status_code == 200, response.text
    return response.json()


def issued_row(rows: list[AttemptQuestionORM], current: dict) -> AttemptQuestionORM:
    return next(q for q in rows if q.id == current["attempt_question_id"])


def answer_body(current: dict, option_id: int) -> dict:
    return {
        "attempt_question_id": current["attempt_question_id"],
        "selected_option_id": option_id,
    }


async def respond(
    client: AsyncClient, attempt_id: int, current: dict, option_id: int
) -> dict:
    response = await client.post(
        f"/api/attempts/{attempt_id}/answers", json=answer_body(current, option_id)
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_answer_validates_snapshot_and_concurrency(game: Game) -> None:
    quiz = await publish(game.admin, game.quizzes[0])
    before = await counters()
    attempt = await start(game.player, quiz)
    another = await start(game.player, quiz)
    attempt_id = attempt["id"]
    url = f"/api/attempts/{attempt_id}/answers"
    _, questions = await saved(attempt_id)
    q1, q2, *_ = sorted(questions, key=lambda q: (abs(q.difficulty - 2), q.id))
    correct = q1.question_snapshot["correct_option_id"]
    wrong = next(o["id"] for o in q1.question_snapshot["options"] if o["id"] != correct)
    body = {"attempt_question_id": q1.id, "selected_option_id": correct}
    assert (await game.player.post(url, json=body)).status_code == 409
    current = await next_view(game.player, attempt_id)
    assert current["attempt_question_id"] == q1.id
    assert (await game.other.post(url, json=body)).status_code == 404
    assert (await game.admin.post(url, json=body)).status_code == 404
    assert (await game.player.post(url, json={**body, "score": 5})).status_code == 422
    assert (
        await game.player.post(url, json={**body, "selected_option_id": 2147483647})
    ).status_code == 422
    assert (
        await game.player.post(
            url,
            json={
                **body,
                "selected_option_id": q2.question_snapshot["correct_option_id"],
            },
        )
    ).status_code == 422
    assert (
        await game.player.post(
            url,
            json={
                "attempt_question_id": q2.id,
                "selected_option_id": q2.question_snapshot["correct_option_id"],
            },
        )
    ).status_code == 409
    foreign = (await saved(another["id"]))[1][0]
    assert (
        await game.player.post(url, json={**body, "attempt_question_id": foreign.id})
    ).status_code == 404
    assert (await saved(attempt_id))[0].score == 0
    replies = await asyncio.gather(
        *(game.player.post(url, json=body) for _ in range(3))
    )
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    result = replies[0].json()
    assert all(r.json() == result for r in replies)
    assert result["is_correct"] and result["awarded_points"] == result["score"] == 1
    assert result["answered_questions"] == 1 and result["remaining_questions"] == 4
    assert result["explanation"] == q1.question_snapshot["explanation"]
    assert result["sources"] and "question_snapshot" not in result
    assert (
        await game.player.post(url, json={**body, "selected_option_id": wrong})
    ).status_code == 409
    second = await next_view(game.player, attempt_id)
    assert second["attempt_question_id"] == q2.id
    correct2 = q2.question_snapshot["correct_option_id"]
    wrong2 = next(
        o["id"] for o in q2.question_snapshot["options"] if o["id"] != correct2
    )
    concurrently = await asyncio.gather(
        game.player.post(url, json=answer_body(second, wrong2)),
        game.player.post(url, json=answer_body(second, correct2)),
    )
    assert sorted(r.status_code for r in concurrently) == [200, 409]
    winner = next(r.json() for r in concurrently if r.status_code == 200)
    assert winner["score"] == 1 + int(winner["is_correct"])
    third = await next_view(game.player, attempt_id)
    q3 = issued_row(questions, third)
    assert q3.id not in {q1.id, q2.id}
    wrong3 = next(
        o["id"]
        for o in q3.question_snapshot["options"]
        if o["id"] != q3.question_snapshot["correct_option_id"]
    )
    answered, simultaneous_next = await asyncio.gather(
        game.player.post(url, json=answer_body(third, wrong3)),
        game.player.get(f"/api/attempts/{attempt_id}/next"),
    )
    assert answered.status_code == simultaneous_next.status_code == 200
    assert not answered.json()["is_correct"] and answered.json()["awarded_points"] == 0
    assert simultaneous_next.json()["position"] in (3, 4)
    row, stored = await saved(attempt_id)
    assert (
        row.score == winner["score"]
        and sum(q.answered_at is not None for q in stored) == 3
    )
    assert (await next_view(game.player, attempt_id))["position"] == 4
    assert await counters() == (
        before[0] + 2,
        before[1] + 10,
        before[2] + 1,
        before[3] + 3,
    )


async def test_answer_rollback(game: Game, monkeypatch: pytest.MonkeyPatch) -> None:
    quiz = await publish(game.admin, game.quizzes[0])
    attempt = await start(game.player, quiz)
    attempt_id = attempt["id"]
    current = await next_view(game.player, attempt_id)
    _, questions = await saved(attempt_id)
    correct = issued_row(questions, current).question_snapshot["correct_option_id"]
    original = AttemptRepository.flush

    async def fail_flush(self: AttemptRepository) -> None:
        await original(self)
        raise RuntimeError("Injected flush failure")

    monkeypatch.setattr(AttemptRepository, "flush", fail_flush)
    response = await game.player.post(
        f"/api/attempts/{attempt_id}/answers", json=answer_body(current, correct)
    )
    assert response.status_code == 500
    row, stored = await saved(attempt_id)
    assert row.score == 0 and issued_row(stored, current).answered_at is None
    monkeypatch.setattr(AttemptRepository, "flush", original)
    assert (await respond(game.player, attempt_id, current, correct))["score"] == 1


async def test_answer_uses_original_options_after_edit(game: Game) -> None:
    quiz = await publish(game.admin, game.quizzes[0])
    attempt = await start(game.player, quiz)
    question = min(
        quiz["questions"], key=lambda q: (abs(q["difficulty"] - 2), q["position"])
    )
    correct = next(o["id"] for o in question["options"] if o["is_correct"])
    options = [
        {
            "text": o["text"] + " edited",
            "position": o["position"],
            "is_correct": o["id"] != correct
            and o["position"]
            == next(x["position"] for x in question["options"] if x["id"] != correct),
        }
        for o in question["options"]
    ]
    changed = await game.admin.patch(
        f"/api/questions/{question['id']}",
        json={
            "expected_revision": question["revision"],
            "options": options,
            "explanation": "New explanation",
        },
    )
    assert changed.status_code == 200, changed.text
    current = await next_view(game.player, attempt["id"])
    assert current["options"] == [
        {"id": o["id"], "text": o["text"]} for o in question["options"]
    ]
    result = await respond(game.player, attempt["id"], current, correct)
    assert result["is_correct"] and result["explanation"] == question["explanation"]


async def finish(
    client: AsyncClient,
    attempt_id: int,
    correct_count: int,
    *,
    already_answered: int = 0,
) -> dict:
    _, questions = await saved(attempt_id)
    for index in range(already_answered, 5):
        current = await next_view(client, attempt_id)
        snapshot = issued_row(questions, current).question_snapshot
        assert snapshot["difficulty"] == current["difficulty"]
        assert current["position"] == index + 1
        assert current["text"] == snapshot["text"]
        assert current["options"] == snapshot["options"]
        assert await next_view(client, attempt_id) == current
        if current["image_url"]:
            response = await client.get(current["image_url"])
            assert (
                response.status_code == 200
                and response.headers["content-type"] == "image/png"
            )
        correct = snapshot["correct_option_id"]
        selected = (
            correct
            if index < correct_count
            else next(o["id"] for o in current["options"] if o["id"] != correct)
        )
        answered = await respond(client, attempt_id, current, selected)
        assert answered["difficulty"] == current["difficulty"]
        assert answered["status"] == ("completed" if index == 4 else "active")
        assert answered["score"] == min(index + 1, correct_count)
        assert answered["answered_questions"] == index + 1
        assert answered["correct_option_id"] == correct
        assert answered["explanation"] == snapshot["explanation"]
        assert answered["sources"] == snapshot["sources"]
    response = await client.get(f"/api/attempts/{attempt_id}/result")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "completed"
    assert result["score"] == result["correct_answers"] == correct_count
    assert result["incorrect_answers"] == 5 - correct_count
    assert result["accuracy"] == correct_count * 20
    assert len(result["questions"]) == 5
    assert sum(m["total"] for m in result["mechanics"]) == 5
    assert sum(m["correct"] for m in result["mechanics"]) == correct_count
    assert sum(m["incorrect"] for m in result["mechanics"]) == 5 - correct_count
    assert {q["attempt_question_id"] for q in result["questions"]} == {
        q.id for q in questions
    }
    for index, question in enumerate(result["questions"]):
        snapshot = issued_row(questions, question).question_snapshot
        assert question["position"] == index + 1
        assert question["source_position"] == snapshot["position"]
        if result["preview"]:
            assert question["source_position"] == index + 1
            assert question["adaptation"] is None
        assert question["text"] == snapshot["text"]
        assert question["options"] == snapshot["options"]
        assert question["sources"] == snapshot["sources"]
        assert question["explanation"] == snapshot["explanation"]
        assert question["awarded_points"] == int(index < correct_count)
    return result


async def test_full_package_and_history(game: Game) -> None:
    """A, E and F: actual job, editor publication and USER gameplay (25 questions)."""
    before = await counters()
    results = []
    for quiz, score in zip(game.quizzes, (0, 5, 3, 2, 4), strict=True):
        ready = await publish(game.admin, quiz)
        attempt = await start(game.player, ready)
        assert (
            await game.player.get(f"/api/attempts/{attempt['id']}/result")
        ).status_code == 409
        result = await finish(game.player, attempt["id"], score)
        assert result["quiz_title"] == quiz["title"]
        assert result["topic_id"] == quiz["topic_id"]
        assert (
            await game.other.get(f"/api/attempts/{attempt['id']}/result")
        ).status_code == 404
        assert (
            await game.admin.get(f"/api/attempts/{attempt['id']}/result")
        ).status_code == 404
        results.append(result)
    assert {m["mechanic"] for r in results for m in r["mechanics"]} == {
        "image_guess",
        "multiple_choice",
    }
    assert any(len(r["mechanics"]) == 1 for r in results)
    assert any(
        source["author"] and source["license"]
        for r in results
        for q in r["questions"]
        if q["mechanic"] == "image_guess"
        for source in q["sources"]
        if source["type"] == "image"
    )
    history = (await game.player.get("/api/attempts")).json()
    assert history["total"] == len(history["items"]) == 5
    assert [item["attempt_id"] for item in history["items"]] == [
        r["attempt_id"] for r in reversed(results)
    ]
    assert all(
        item["answered_questions"] == 5 and "questions" not in item
        for item in history["items"]
    )
    first = (await game.player.get("/api/attempts?limit=2")).json()
    second = (await game.player.get("/api/attempts?limit=2&offset=2")).json()
    assert first["items"] + second["items"] == history["items"][:4]
    assert (await game.player.get("/api/attempts?limit=0")).status_code == 422
    assert (await game.player.get("/api/attempts?status=active")).json()["total"] == 0
    quiz_id = results[0]["quiz_id"]
    filtered = (
        await game.player.get(
            f"/api/attempts?quiz_id={quiz_id}&topic_id={results[0]['topic_id']}&status=completed"
        )
    ).json()
    assert (
        filtered["total"] == 1
        and filtered["items"][0]["attempt_id"] == results[0]["attempt_id"]
    )
    assert (await game.other.get("/api/attempts")).json()["total"] == 0
    assert await counters() == (
        before[0] + 5,
        before[1] + 25,
        before[2] + 1,
        before[3] + 25,
    )


async def test_historical_result_and_new_revision(game: Game) -> None:
    """B: edits of future question, title and options preserve the original result."""
    quiz = await publish(game.admin, game.quizzes[0])
    attempt = await start(game.player, quiz)
    attempt_id = attempt["id"]
    _, saved_questions = await saved(attempt_id)
    original = [q.question_snapshot for q in saved_questions]
    first = await next_view(game.player, attempt_id)
    first_snapshot = issued_row(saved_questions, first).question_snapshot
    await respond(game.player, attempt_id, first, first_snapshot["correct_option_id"])
    question = next(
        q for q in quiz["questions"] if q["id"] != first_snapshot["question_id"]
    )
    source_index = question["position"] - 1
    new_correct = next(
        o["position"] for o in question["options"] if not o["is_correct"]
    )
    changed = await game.admin.patch(
        f"/api/questions/{question['id']}",
        json={
            "expected_revision": question["revision"],
            "text": question["text"] + " changed",
            "explanation": "Revised explanation",
            "options": [
                {
                    "position": o["position"],
                    "text": o["text"] + " changed",
                    "is_correct": o["position"] == new_correct,
                }
                for o in question["options"]
            ],
            "sources": [
                {"source_id": s["source_id"], "evidence": s["evidence"] + " changed"}
                for s in question["sources"]
            ],
        },
    )
    assert changed.status_code == 200, changed.text
    current_quiz = (await game.admin.get(f"/api/quizzes/{quiz['id']}")).json()
    assert current_quiz["status"] == "draft"
    renamed = await game.admin.patch(
        f"/api/quizzes/{quiz['id']}",
        json={
            "expected_revision": current_quiz["revision"],
            "title": "Historical title changed",
        },
    )
    assert renamed.status_code == 200
    result = await finish(game.player, attempt_id, 5, already_answered=1)
    assert result["quiz_title"] == quiz["title"]
    historical = next(
        q for q in result["questions"] if q["source_position"] == source_index + 1
    )
    assert historical["text"] == question["text"]
    assert [q.question_snapshot for q in (await saved(attempt_id))[1]] == original
    ready = await publish(game.admin, renamed.json())
    new = await start(game.player, ready)
    new_row, new_questions = await saved(new["id"])
    assert (
        new_row.quiz_title == ready["title"]
        and new_row.quiz_revision == ready["revision"]
    )
    assert (
        new_questions[source_index].question_snapshot["text"] == changed.json()["text"]
    )
    assert (
        new_questions[source_index].question_snapshot["correct_option_id"]
        != original[source_index]["correct_option_id"]
    )
    assert (
        await game.player.get(f"/api/attempts/{attempt_id}/result")
    ).json() == result


async def test_snapshot_media_survives_editor_replacement(game: Game) -> None:
    images = [
        (quiz, question)
        for quiz in game.quizzes
        for question in quiz["questions"]
        if question["type"] == "image_guess"
    ]
    quiz, question = images[0]
    _, other_image = next(
        (other, q) for other, q in images if other["id"] != quiz["id"]
    )
    quiz = await publish(game.admin, quiz)
    attempt = await start(game.player, quiz)
    attempt_id = attempt["id"]
    _, rows = await saved(attempt_id)
    original = next(row for row in rows if row.question_id == question["id"])
    changed = await game.admin.patch(
        f"/api/questions/{question['id']}",
        json={
            "expected_revision": question["revision"],
            "text": other_image["text"],
            "explanation": other_image["explanation"],
            "image_source_id": other_image["image_source_id"],
            "options": [
                {
                    "position": o["position"],
                    "text": o["text"],
                    "is_correct": o["is_correct"],
                }
                for o in other_image["options"]
            ],
            "sources": [
                {"source_id": s["source_id"], "evidence": s["evidence"]}
                for s in other_image["sources"]
            ],
        },
    )
    assert changed.status_code == 200, changed.text
    result = await finish(game.player, attempt_id, 5)
    image = next(
        q for q in result["questions"] if q["attempt_question_id"] == original.id
    )
    assert image["image_url"] and image["text"] == original.question_snapshot["text"]
    assert (await game.player.get(image["image_url"])).status_code == 200
    source_ids = {source["id"] for source in image["sources"]}
    assert question["image_source_id"] in source_ids
    assert other_image["image_source_id"] not in source_ids
    updated_quiz = (await game.admin.get(f"/api/quizzes/{quiz['id']}")).json()
    ready = await publish(game.admin, updated_quiz)
    fresh = await start(game.player, ready)
    _, fresh_rows = await saved(fresh["id"])
    new_question = next(row for row in fresh_rows if row.question_id == question["id"])
    assert (
        new_question.question_snapshot["image"]["source_id"]
        == other_image["image_source_id"]
    )
    assert (
        original.question_snapshot["image"]["source_id"] == question["image_source_id"]
    )


@pytest.mark.parametrize("game", ["culture"], indirect=True)
async def test_preview_complete_excluded_from_history(game: Game) -> None:
    """D: preview of a draft with no publication or adaptation side effects."""
    quiz = game.quizzes[0]
    before = await counters()
    url = f"/api/quizzes/{quiz['id']}/attempts"
    body = {"request_id": str(uuid4()), "preview": True}
    assert (await game.player.post(url, json=body)).status_code == 403
    started = await game.admin.post(url, json=body)
    assert started.status_code == 200
    assert (
        await game.admin.post(url, json={**body, "preview": False})
    ).status_code == 409
    result = await finish(game.admin, started.json()["id"], 3)
    assert result["preview"]
    assert (await game.admin.get(f"/api/quizzes/{quiz['id']}")).json() == quiz
    history = (
        await game.admin.get("/api/attempts", params={"quiz_id": quiz["id"]})
    ).json()
    assert history["total"] == 0
    assert await counters() == (before[0] + 1, before[1] + 5, *before[2:])


async def test_final_answer_atomic_and_replay(
    game: Game, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C: final answer commits with completed_at or rolls back together."""
    quiz = await publish(game.admin, game.quizzes[0])
    attempt = await start(game.player, quiz)
    attempt_id = attempt["id"]
    _, questions = await saved(attempt_id)
    for _ in range(4):
        current = await next_view(game.player, attempt_id)
        question = issued_row(questions, current)
        await respond(
            game.player,
            attempt_id,
            current,
            question.question_snapshot["correct_option_id"],
        )
    final = await next_view(game.player, attempt_id)
    correct = issued_row(questions, final).question_snapshot["correct_option_id"]
    original = AttemptRepository.flush

    async def fail_flush(self: AttemptRepository) -> None:
        await original(self)
        raise RuntimeError("Final commit failure")

    monkeypatch.setattr(AttemptRepository, "flush", fail_flush)
    url = f"/api/attempts/{attempt_id}/answers"
    body = answer_body(final, correct)
    assert (await game.player.post(url, json=body)).status_code == 500
    row, stored = await saved(attempt_id)
    assert row.status == "active" and row.score == 4 and row.completed_at is None
    assert issued_row(stored, final).answered_at is None
    monkeypatch.setattr(AttemptRepository, "flush", original)
    replies = await asyncio.gather(
        game.player.post(url, json=body), game.player.post(url, json=body)
    )
    assert replies[0].status_code == replies[1].status_code == 200
    assert replies[0].json() == replies[1].json()
    assert replies[0].json()["status"] == "completed"
    row, stored = await saved(attempt_id)
    assert row.score == 5 and row.completed_at >= row.started_at
    completed_at = row.completed_at
    assert (await game.player.post(url, json=body)).json() == replies[0].json()
    assert (
        await game.player.post(url, json=answer_body(final, 2147483647))
    ).status_code == 409
    completed = await next_view(game.player, attempt_id)
    assert completed["status"] == "completed" and "options" not in completed
    assert (await saved(attempt_id))[0].completed_at == completed_at
    assert len(stored) == 5


async def test_restart_with_active_attempt() -> None:
    app = create_app()
    async with app.router.lifespan_context(app), AsyncExitStack() as stack:
        admin, player = [
            await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
            )
            for _ in range(2)
        ]
        await login(admin)
        await create_player(admin, player)
        topic = await topic_id("cinema")
        job = (
            await admin.post(
                f"/api/topics/{topic}/generate", json={"request_id": uuid4().hex}
            )
        ).json()
        generated = await wait_status(admin, job["id"], "completed")
        quiz = (await admin.get(f"/api/quizzes/{generated['quizzes'][0]['id']}")).json()
        quiz = await publish(admin, quiz)
        attempt = await start(player, quiz)
        _, questions = await saved(attempt["id"])
        for _ in range(2):
            issued = await next_view(player, attempt["id"])
            snapshot = issued_row(questions, issued).question_snapshot
            await respond(player, attempt["id"], issued, snapshot["correct_option_id"])
        profile_url = f"/api/adaptation/{topic}"
        profile = (await player.get(profile_url)).json()
        assert profile["difficulty_level"] == 3 and profile["total_answers"] == 2
        current = await next_view(player, attempt["id"])
        cookies = httpx.Cookies(player.cookies)
    restarted = create_app()
    async with (
        restarted.router.lifespan_context(restarted),
        AsyncClient(
            transport=ASGITransport(app=restarted),
            base_url="http://test",
            cookies=cookies,
        ) as player,
    ):
        assert await next_view(player, attempt["id"]) == current
        assert (await player.get(profile_url)).json() == profile
        active_history = (await player.get("/api/attempts?status=active")).json()
        assert (
            active_history["total"] == 1
            and active_history["items"][0]["answered_questions"] == 2
        )
        result = await finish(player, attempt["id"], 2, already_answered=2)
        assert result["score"] == 2
        assert (await player.get(profile_url)).json()["total_answers"] == 5
