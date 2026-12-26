from pydantic import BaseModel, ConfigDict, Field


class ExternalDTO(BaseModel):
    model_config = ConfigDict(strict=True)


class RankedPage(ExternalDTO):
    article: str
    views: int = Field(ge=0)
    rank: int = Field(ge=1)


class Ranking(ExternalDTO):
    year: str
    month: str
    day: str
    articles: list[RankedPage]


class Page(ExternalDTO):
    pageid: int
    ns: int
    title: str
    fullurl: str
    lastrevid: int
    extract: str = ""
    pageprops: dict = Field(default_factory=dict)


class Entity(ExternalDTO):
    id: str
    labels: dict = Field(default_factory=dict)
    aliases: dict = Field(default_factory=dict)
    sitelinks: dict = Field(default_factory=dict)
    descriptions: dict = Field(default_factory=dict)
    claims: dict = Field(default_factory=dict)
    lastrevid: int | None = None


class ImageInfo(ExternalDTO):
    pageid: int | None = None
    lastrevid: int | None = None
    url: str
    descriptionurl: str
    mime: str
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    thumburl: str | None = None
    thumbmime: str | None = None
    thumbwidth: int | None = None
    thumbheight: int | None = None
    sha1: str
    extmetadata: dict
