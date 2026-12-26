from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, model_validator


class TopicOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    external_id: str
    title: str
    description: str
    category: str
    source_url: str
    image_url: str | None
    popularity_value: int
    popularity_rank: int
    popularity_date: date
    fetched_at: datetime
    popularity_source: str = "ru.wikipedia.org pageviews (all-access)"

    @model_validator(mode="after")
    def synthetic_source(self) -> "TopicOut":
        if self.external_id.startswith("synthetic:"):
            self.popularity_source = "synthetic fixture (offline)"
        elif self.external_id.startswith("offline:"):
            self.popularity_source = "Wikimedia offline (unranked)"
        return self
