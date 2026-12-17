from datetime import date, datetime

from pydantic import BaseModel, ConfigDict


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
