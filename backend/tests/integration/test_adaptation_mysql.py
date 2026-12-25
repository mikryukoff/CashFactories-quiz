import asyncio
from uuid import uuid4

import pytest
from httpx import AsyncClient, Response

from backend.app.infrastructure.db.database import get_session_factory
from backend.app.infrastructure.db.models.gameplay import (
    AdaptationEventORM,
    AdaptationProfileORM,
)
from backend.app.infrastructure.repositories.adaptation_repository import (
    AdaptationRepository,
)
from backend.app.infrastructure.repositories.attempt_repository import AttemptRepository
from backend.tests.integration.test_gameplay_mysql import (
    Game,
    answer_body,
    counters,
    finish,
    next_view,
    publish,
    saved,
    start,
)
from backend.tests.integration.test_gameplay_mysql import (
    game as game,
)
from backend.tests.integration.test_gameplay_mysql import (
    isolated as isolated,
)
from backend.tests.integration.test_gameplay_mysql import (
    pytestmark as pytestmark,
)
from backend.tests.integration.test_generation_jobs_mysql import topic_id, wait_status


async def profile_and_events(
    attempt_id: int,
) -> tuple[AdaptationProfileORM, list[AdaptationEventORM]]:
    attempt, _ = await saved(attempt_id)
    assert attempt.topic_id
    async with get_session_factory()() as session:
        repo = AdaptationRepository(session)
        profile = await repo.get_profile(attempt.user_id, attempt.topic_id)
        assert profile
        return profile, await repo.list_events(profile.id)


async def choice(client: AsyncClient, attempt_id: int, correct: bool = True) -> dict:
    current = await next_view(client, attempt_id)
    _, rows = await saved(attempt_id)
    row = next(q for q in rows if q.id == current["attempt_question_id"])
    right = row.question_snapshot["correct_option_id"]
    selected = next(
        o["id"] for o in current["options"] if (o["id"] == right) == correct
    )
    return answer_body(current, selected)


async def submit(client: AsyncClient, attempt_id: int, body: dict) -> Response:
    return await client.post(f"/api/attempts/{attempt_id}/answers", json=body)


async def test_parallel_answers_share_one_profile(game: Game) -> None:
    quizzes = [await publish(game.admin, quiz) for quiz in game.quizzes[:2]]
    ids = [(await start(game.player, quiz))["id"] for quiz in quizzes]
    before = await counters()
    for index, correct in enumerate((True, False), 1):
        bodies = [await choice(game.player, aid, correct) for aid in ids]
        responses = await asyncio.gather(
            *(
                submit(game.player, aid, body)
                for aid, body in zip(ids, bodies, strict=True)
            )
        )
        assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
        for aid, body, reply in zip(ids, bodies, responses, strict=True):
            assert (await submit(game.player, aid, body)).json() == reply.json()
            attempt, rows = await saved(aid)
            assert attempt.score == 1
            assert sum(q.answered_at is not None for q in rows) == index
        profile, events = await profile_and_events(ids[0])
        assert (profile.total_answers, profile.correct_answers) == (2 * index, 2)
        assert (profile.correct_streak, profile.incorrect_streak) == (0, 0)
        assert profile.difficulty_level == (3 if correct else 2)
        assert [event.reason for event in events] == [
            "unchanged",
            "increase",
            "unchanged",
            "decrease",
        ][: 2 * index]
        assert len({e.attempt_question_id for e in events}) == 2 * index
        assert {e.attempt_question_id for e in events[-2:]} == {
            body["attempt_question_id"] for body in bodies
        }
    assert await counters() == (*before[:2], before[2] + 1, before[3] + 4)


@pytest.mark.parametrize("previous", [0, 4])
async def test_event_failure_rolls_back_game_and_profile(
    game: Game, monkeypatch: pytest.MonkeyPatch, previous: int
) -> None:
    quiz = await publish(game.admin, game.quizzes[0])
    aid = (await start(game.player, quiz))["id"]
    for _ in range(previous):
        body = await choice(game.player, aid)
        assert (await submit(game.player, aid, body)).status_code == 200
    before = await counters()
    original = AdaptationRepository.add_event
    body = await choice(game.player, aid)
    inserted = []

    async def fail(
        self: AdaptationRepository, entity: AdaptationEventORM
    ) -> AdaptationEventORM:
        inserted.append((await original(self, entity)).id)
        raise RuntimeError("Injected event failure after flush")

    with monkeypatch.context() as patch:
        patch.setattr(AdaptationRepository, "add_event", fail)
        assert (await submit(game.player, aid, body)).status_code == 500
    assert len(inserted) == 1
    attempt, rows = await saved(aid)
    assert attempt.status == "active" and attempt.completed_at is None
    assert attempt.score == previous
    assert sum(q.answered_at is not None for q in rows) == previous
    assert await counters() == before
    if previous:
        profile, events = await profile_and_events(aid)
        assert (
            profile.total_answers == profile.correct_answers == len(events) == previous
        )
        assert profile.correct_streak == 0
    assert (await submit(game.player, aid, body)).status_code == 200
    profile, events = await profile_and_events(aid)
    assert profile.total_answers == len(events) == previous + 1


async def controlled_quiz(game: Game, index: int = 0) -> dict:
    quiz = game.quizzes[index]
    for question, level in zip(quiz["questions"], (2, 2, 1, 3, 2), strict=True):
        edit = await game.admin.patch(
            f"/api/questions/{question['id']}",
            json={"expected_revision": question["revision"], "difficulty": level},
        )
        assert edit.status_code == 200
    current = (await game.admin.get(f"/api/quizzes/{quiz['id']}")).json()
    return await publish(game.admin, current)


async def test_two_players_receive_different_orders(game: Game) -> None:
    quiz = await controlled_quiz(game)
    other_quiz = await controlled_quiz(game, 1)
    for client, sequence, expected in (
        (game.player, "11001", [1, 2, 4, 5, 3]),
        (game.other, "00110", [1, 2, 3, 5, 4]),
    ):
        aid = (await start(client, quiz))["id"]
        _, rows = await saved(aid)
        snapshots = {row.id: row.question_snapshot for row in rows}
        for pos, outcome in enumerate(sequence, 1):
            view = await next_view(client, aid)
            snapshot = snapshots[view["attempt_question_id"]]
            assert view["position"] == pos and snapshot["position"] == expected[pos - 1]
            assert view["difficulty"] == snapshot["difficulty"]
            if pos == 3:
                other_id = (await start(client, other_quiz))["id"]
                other_view = await next_view(client, other_id)
                assert other_view["difficulty"] == view["difficulty"]
                assert view["difficulty"] == (3 if client is game.player else 1)
            body = await choice(client, aid, outcome == "1")
            assert body["attempt_question_id"] == view["attempt_question_id"]
            assert (await submit(client, aid, body)).status_code == 200
        profile, events = await profile_and_events(aid)
        assert profile.total_answers == 5
        assert profile.difficulty_level == 2
        assert [e.new_difficulty for e in events] == [
            2,
            3 if client is game.player else 1,
            3 if client is game.player else 1,
            2,
            2,
        ]
        _, stored = await saved(aid)
        assert snapshots == {row.id: row.question_snapshot for row in stored}
        result = (await client.get(f"/api/attempts/{aid}/result")).json()
        assert [q["source_position"] for q in result["questions"]] == expected
        assert [q["adaptation"]["id"] for q in result["questions"]] == [
            e.id for e in events
        ]


async def test_issued_question_survives_another_attempt(game: Game) -> None:
    quiz = await controlled_quiz(game)
    held, active = [(await start(game.player, quiz))["id"] for _ in range(2)]
    current = await next_view(game.player, held)
    body = await choice(game.player, held)
    for _ in range(2):
        answer = await choice(game.player, active)
        assert (await submit(game.player, active, answer)).status_code == 200
    assert (await profile_and_events(active))[0].difficulty_level == 3
    assert await next_view(game.player, held) == current
    assert (await submit(game.player, held, body)).status_code == 200
    assert (await next_view(game.player, held))["difficulty"] == 3


async def test_profile_api_access_paging_and_reset(game: Game) -> None:
    quiz = await controlled_quiz(game)
    client = game.player
    topic = quiz["topic_id"]
    url = f"/api/adaptation/{topic}"
    before = await counters()
    for method, suffix in (("GET", ""), ("GET", "/events"), ("POST", "/reset")):
        denied = await game.other.request(method, url + suffix, headers={"cookie": ""})
        assert denied.status_code == 401
        missing = await client.request(method, "/api/adaptation/2147483647" + suffix)
        assert missing.status_code == 404
        reply = await client.request(method, url + suffix)
        assert reply.status_code == 200 and "no-store" in reply.headers["cache-control"]
    initial = (await client.get(url)).json()
    assert initial == dict(
        topic_id=topic,
        difficulty_level=2,
        correct_streak=0,
        incorrect_streak=0,
        total_answers=0,
        correct_answers=0,
        accuracy=0,
        updated_at=None,
    )
    assert (await client.get(url + "/events")).json()["total"] == 0
    assert await counters() == before
    aid = (await start(client, quiz))["id"]
    feedback = []
    for flag in "11001":
        body = await choice(client, aid, flag == "1")
        response = (await submit(client, aid, body)).json()
        event = response["adaptation"]
        assert set(event) == {
            "id",
            "event_type",
            "old_difficulty",
            "new_difficulty",
            "reason",
            "created_at",
            "attempt_question_id",
        }
        assert event["event_type"] == "answer"
        assert event["attempt_question_id"] == body["attempt_question_id"]
        feedback.append(event)
    profile, events = await profile_and_events(aid)
    assert [e.id for e in events] == [e["id"] for e in feedback]
    assert (await client.get(url)).json() == {
        **initial,
        "total_answers": 5,
        "correct_answers": 3,
        "correct_streak": 1,
        "accuracy": 60,
        "updated_at": profile.updated_at.isoformat(),
    }
    for other in (game.other, game.admin):
        query = f"?user_id={profile.user_id}&profile_id={profile.id}"
        assert (await other.get(url + query)).json() == initial
        assert (await other.get(url + "/events" + query)).json()["items"] == []
        assert (await other.post(url + "/reset" + query)).json() == initial
    assert (
        await client.post(
            url + "/reset", json={"user_id": profile.user_id, "difficulty_level": 3}
        )
    ).status_code == 422
    for params in ("limit=0", "limit=101", "offset=-1"):
        assert (await client.get(url + "/events?" + params)).status_code == 422
    page = (await client.get(url + "/events?limit=2&offset=1")).json()
    assert page == {"items": feedback[::-1][1:3], "limit": 2, "offset": 1, "total": 5}
    result_url = f"/api/attempts/{aid}/result"
    result = (await client.get(result_url)).json()
    assert [q["adaptation"] for q in result["questions"]] == feedback
    reset = (await client.post(url + "/reset")).json()
    assert reset["updated_at"] and reset == {
        **initial,
        "updated_at": reset["updated_at"],
    }
    assert (await client.post(url + "/reset", json={})).json() == reset
    assert (await client.get(result_url)).json() == result
    assert (await submit(client, aid, body)).json() == response
    assert (await client.get(url)).json() == reset
    history = (await client.get(url + "/events")).json()
    assert history["total"] == 6 and history["items"][1:] == feedback[::-1]
    last = history["items"][0]
    assert last["event_type"] == last["reason"] == "reset"
    assert last["created_at"] == reset["updated_at"]
    assert last["old_difficulty"] == last["new_difficulty"] == 2
    assert last["attempt_question_id"] is None
    assert (await profile_and_events(aid))[0].id == profile.id


async def test_reset_preserves_issue_and_serializes_with_answer(game: Game) -> None:
    client = game.player
    quiz = await controlled_quiz(game)
    url = f"/api/adaptation/{quiz['topic_id']}/reset"
    aid = (await start(client, quiz))["id"]
    for _ in range(2):
        await submit(client, aid, await choice(client, aid))
    held = await next_view(client, aid)
    assert held["difficulty"] == 3
    assert (await client.post(url)).json()["difficulty_level"] == 2
    assert await next_view(client, aid) == held
    answer = (await submit(client, aid, await choice(client, aid))).json()
    assert answer["difficulty"] == 3 and answer["adaptation"]["old_difficulty"] == 2
    body = await choice(client, aid)
    reset, reply = await asyncio.gather(client.post(url), submit(client, aid, body))
    assert reset.status_code == reply.status_code == 200
    assert reset.json()["total_answers"] == 0
    profile, events = await profile_and_events(aid)
    assert len(events) == 6 and events[2].reason == "reset"
    assert profile.difficulty_level == 2 and profile.incorrect_streak == 0
    if events[-1].reason == "reset":
        assert events[-2].reason == "increase" and events[-1].old_difficulty == 3
        count = 0
    else:
        assert events[-2].reason == "reset" and events[-1].reason == "unchanged"
        count = 1
    assert (
        profile.total_answers
        == profile.correct_answers
        == profile.correct_streak
        == count
    )
    assert (await saved(aid))[0].score == 4
    assert (await submit(client, aid, body)).json() == reply.json()


async def test_independent_topics_and_admin_preview(game: Game) -> None:
    admin = game.admin
    quiz = await controlled_quiz(game)
    aid = (await start(admin, quiz))["id"]
    for _ in range(2):
        await submit(admin, aid, await choice(admin, aid))
    profile, events = await profile_and_events(aid)
    assert profile.difficulty_level == 3
    preview = await start(admin, quiz, preview=True)
    await finish(admin, preview["id"], 5)
    topic = await topic_id("culture")
    other_url = f"/api/adaptation/{topic}"
    assert (await admin.get(other_url)).json()["total_answers"] == 0
    job = (
        await admin.post(
            f"/api/topics/{topic}/generate", json={"request_id": uuid4().hex}
        )
    ).json()
    generated = await wait_status(admin, job["id"], "completed")
    draft = (await admin.get(f"/api/quizzes/{generated['quizzes'][0]['id']}")).json()
    other = (await start(admin, await publish(admin, draft)))["id"]
    reply = (await submit(admin, other, await choice(admin, other, False))).json()
    assert reply["adaptation"]["old_difficulty"] == 2
    independent = (await admin.get(other_url)).json()
    assert independent["total_answers"] == independent["incorrect_streak"] == 1
    assert (await admin.get(other_url + "/events")).json()["items"] == [
        reply["adaptation"]
    ]
    unchanged, stored = await profile_and_events(aid)
    assert unchanged.total_answers == 2 and unchanged.difficulty_level == 3
    assert [e.id for e in stored] == [e.id for e in events]


@pytest.mark.parametrize("answered", [1, 5])
async def test_i06_answers_stay_without_events(game: Game, answered: int) -> None:
    client = game.player
    quiz = await controlled_quiz(game)
    aid = (await start(client, quiz))["id"]
    before = await counters()
    async with get_session_factory().begin() as session:
        repo = AttemptRepository(session)
        attempt = await repo.get_by_id(aid)
        assert attempt
        rows = await repo.list_questions(aid)
        for index, row in enumerate(rows[: answered + 1], 1):
            row.shown_position = index
            if index <= answered:
                row.selected_option_id = row.question_snapshot["correct_option_id"]
                row.is_correct = True
                row.answered_at = attempt.started_at
        attempt.score = answered
        if answered == 5:
            attempt.status = "completed"
            attempt.completed_at = attempt.started_at
        replay = {
            "attempt_question_id": rows[0].id,
            "selected_option_id": rows[0].selected_option_id,
        }
        second = rows[1].id
    assert (await submit(client, aid, replay)).json()["adaptation"] is None
    assert await counters() == before
    if answered == 1:
        assert (await next_view(client, aid))["attempt_question_id"] == second
    result = await finish(client, aid, 5, already_answered=answered)
    assert [q["adaptation"] is None for q in result["questions"]] == [
        True
    ] * answered + [False] * (5 - answered)
    assert (await submit(client, aid, replay)).json()["adaptation"] is None
    if answered == 1:
        profile, events = await profile_and_events(aid)
        assert profile.total_answers == len(events) == 4
    else:
        assert await counters() == before
