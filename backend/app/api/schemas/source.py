from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator

from backend.app.domain.enums import SourceStatus, SourceType


class SourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    topic_id: int
    type: SourceType
    title: str
    url: str
    content: str | None
    license: str | None
    author: str | None
    source_metadata: dict[str, object]
    status: SourceStatus
    fetched_at: datetime

    @field_validator("source_metadata")
    @classmethod
    def public_metadata(cls, value: dict[str, object]) -> dict[str, object]:
        return {k: v for k, v in value.items() if k != "snapshot"}
