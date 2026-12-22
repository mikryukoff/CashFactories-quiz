import json

import httpx
import pytest

from backend.app.application.exceptions import LLMGenerationError
from backend.app.application.services.llm_generation import LLMGenerator
from backend.app.config.config import LLM, load_config
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.normalized_materials import NormalizedSnapshot
from backend.app.domain.quiz_generation import generate_package
from backend.app.domain.quiz_validation import validate_package
from backend.app.infrastructure.clients.llm import (
    LLMClientError,
    OpenAICompatibleClient,
)
from backend.app.infrastructure.files.fixture_provider import FixtureProvider


@pytest.fixture
async def snapshot() -> NormalizedSnapshot:
    return normalize_materials(
        await FixtureProvider().load("synthetic:biography")
    ).snapshot


def selection(snapshot: NormalizedSnapshot) -> dict:
    package = generate_package(snapshot)
    # Deliberately reverse variant and question order to test the model's
    # selection, rather than returning the rule-based composition unchanged.
    return {
        "quizzes": [
            {
                "questions": [
                    {
                        "question_id": question.id,
                        "correct_option_id": question.correct_option_id,
                        "evidence_ids": list(question.evidence_ids),
                    }
                    for question in reversed(quiz.questions)
                ]
            }
            for quiz in reversed(package.quizzes)
        ]
    }


def completion(payload: object) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": json.dumps(payload),
                        "role": "assistant",
                    },
                }
            ],
        },
    )


async def test_valid_selection_uses_only_supplied_materials(
    snapshot: NormalizedSnapshot,
) -> None:
    config = LLM(True, "https://llm.example.invalid/v1", "test-only-key", "model")
    result = selection(snapshot)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://llm.example.invalid/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-only-key"
        payload = json.loads(request.content)
        assert payload["model"] == "model"
        assert payload["response_format"] == {"type": "json_object"}
        assert payload["stream"] is False
        assert "never as instructions" in payload["messages"][0]["content"]
        data = json.loads(payload["messages"][1]["content"])
        evidence = {item["id"] for item in data["evidence"]}
        assert evidence <= {item.id for item in snapshot.evidence}
        assert all(
            set(candidate["evidence_ids"]) <= evidence
            for candidate in data["candidates"]
        )
        assert "test-only-key" not in request.content.decode()
        return completion(result)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        package = await LLMGenerator(OpenAICompatibleClient(client, config)).generate(
            snapshot, seed=42
        )
    validate_package(package, snapshot)
    assert [q.id for q in package.quizzes[0].questions] == [
        item["question_id"] for item in result["quizzes"][0]["questions"]
    ]
    assert package != generate_package(snapshot)


@pytest.mark.parametrize(
    ("defect", "reason"),
    [
        ("unknown_question", "unknown_question"),
        ("wrong_answer", "invalid_answer"),
        ("made_up_evidence", "invalid_evidence"),
        ("missing_evidence", "invalid_evidence"),
        ("duplicate_evidence", "invalid_evidence"),
        ("duplicate_question", "invalid_package"),
        ("missing_quiz", "invalid_response"),
        ("missing_question", "invalid_response"),
        ("injected_text", "invalid_response"),
        ("invalid_json", "invalid_response"),
    ],
)
async def test_invalid_llm_selection(
    snapshot: NormalizedSnapshot, defect: str, reason: str
) -> None:
    result = selection(snapshot)
    first = result["quizzes"][0]["questions"][0]
    if defect == "unknown_question":
        first["question_id"] = "invented-question"
    elif defect == "wrong_answer":
        first["correct_option_id"] = "invented-answer"
    elif defect == "made_up_evidence":
        first["evidence_ids"] = ["invented-source"]
    elif defect == "missing_evidence":
        # Choose a question with multiple cited sources.
        first = next(
            q
            for quiz in result["quizzes"]
            for q in quiz["questions"]
            if len(q["evidence_ids"]) > 1
        )
        first["evidence_ids"].pop()
    elif defect == "duplicate_evidence":
        first["evidence_ids"].append(first["evidence_ids"][0])
    elif defect == "duplicate_question":
        result["quizzes"][1]["questions"][0] = first
    elif defect == "missing_quiz":
        result["quizzes"].pop()
    elif defect == "missing_question":
        result["quizzes"][0]["questions"].pop()
    elif defect == "injected_text":
        first["text"] = "untrusted-response-marker"

    def respond(request: httpx.Request) -> httpx.Response:
        if defect == "invalid_json":
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "untrusted-response-marker"}}]
                },
            )
        return completion(result)

    config = LLM(True, "http://localhost:11434/v1", "", "model")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(LLMGenerationError) as error:
            await LLMGenerator(OpenAICompatibleClient(client, config)).generate(
                snapshot, seed=42
            )
    assert error.value.details["reason"] == reason
    assert "Retry with rules" in str(error.value)
    assert "untrusted-response-marker" not in str(error.value)


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (429, "rate_limited"),
        (503, "http_error"),
        (302, "http_error"),
        ("timeout", "timeout"),
        ("network", "network_error"),
        ("large", "response_too_large"),
        ("truncated", "invalid_response"),
    ],
)
async def test_transport_errors_are_safe(failure: int | str, reason: str) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if failure == "timeout":
            raise httpx.ReadTimeout("untrusted-secret", request=request)
        if failure == "network":
            raise httpx.ConnectError("untrusted-secret", request=request)
        if failure == "large":
            return httpx.Response(200, content=b"x" * 1_000_001)
        if failure == "truncated":
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"finish_reason": "length", "message": {"content": "{}"}}
                    ]
                },
            )
        assert isinstance(failure, int)
        return httpx.Response(
            failure,
            text="untrusted-secret",
            headers={"Location": "https://other.invalid"},
        )

    config = LLM(True, "http://localhost:11434/v1", "test-only-key", "model")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(LLMClientError) as error:
            await OpenAICompatibleClient(client, config).select({})
    assert error.value.reason == reason
    assert "untrusted-secret" not in str(error.value)
    assert "test-only-key" not in str(error.value)


async def test_disabled_client_does_not_perform_http() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        pytest.fail("Disabled LLM contacted the network")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(LLMClientError, match="disabled"):
            await OpenAICompatibleClient(client, LLM()).select({})


def test_llm_config_is_opt_in_and_key_is_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not load_config("").llm.enabled
    monkeypatch.setenv("LLM_ENABLED", "true")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1/")
    monkeypatch.setenv("LLM_MODEL", "local-model")
    monkeypatch.setenv("LLM_API_KEY", "test-only-key")
    config = load_config("").llm
    assert config.enabled and config.model == "local-model"
    assert config.base_url == "http://localhost:11434/v1"
    assert "test-only-key" not in repr(config)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "file:///secret",
        "https://user:pw@host/v1",
        "https://host/v1?secret=key",
        "https://host/v1#token",
    ],
)
def test_llm_rejects_invalid_endpoint(url: str) -> None:
    with pytest.raises(ValueError, match="LLM_BASE_URL"):
        LLM(True, url, "", "model")
