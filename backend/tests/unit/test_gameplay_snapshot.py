from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from backend.app.application.services.attempt_snapshot import QuestionSnapshot


def snapshot_data() -> dict:
    return {
        "version": 1,
        "question_id": 10,
        "revision": 1,
        "position": 1,
        "text": "Question?",
        "mechanic": "multiple_choice",
        "difficulty": 2,
        "explanation": "Evidence explains answer",
        "options": [{"id": i, "text": f"Option {i}"} for i in range(1, 5)],
        "correct_option_id": 3,
        "sources": [
            {
                "id": 1,
                "type": "fact",
                "title": "Evidence",
                "url": "synthetic:test",
                "evidence": "Fact",
                "fetched_at": datetime.now(UTC).isoformat(),
                "fingerprint": "abc",
                "revision": "r1",
                "license": None,
                "author": None,
                "attribution": None,
                "license_url": None,
            }
        ],
        "image": None,
    }


def test_snapshot_roundtrip_and_independent_copy() -> None:
    data = snapshot_data()
    snapshot = QuestionSnapshot.model_validate(data)
    encoded = snapshot.model_dump(mode="json")
    data["options"][0]["text"] = "Changed"
    assert encoded["options"][0]["text"] == "Option 1"
    assert QuestionSnapshot.model_validate(encoded) == snapshot


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"correct_option_id": 100},
        {"difficulty": 4},
        {"mechanic": "image_guess"},
        {"options": [{"id": 1, "text": "Repeated"}] * 4},
        {"sources": []},
    ],
)
def test_snapshot_rejects_invalid_version_or_structure(change: dict) -> None:
    with pytest.raises(ValidationError):
        QuestionSnapshot.model_validate({**snapshot_data(), **change})
