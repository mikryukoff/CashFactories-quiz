from datetime import date, timedelta

from pydantic import ValidationError

from backend.app.infrastructure.clients.dto import Ranking
from backend.app.infrastructure.clients.http import WikimediaError, WikimediaHTTP


class PageviewsClient:
    def __init__(self, http: WikimediaHTTP) -> None:
        self.http = http

    async def latest(self, today: date) -> tuple[date, Ranking]:
        for days in range(1, 8):
            day = today - timedelta(days=days)
            url = f"https://wikimedia.org/api/rest_v1/metrics/pageviews/top/ru.wikipedia/all-access/{day:%Y/%m/%d}"
            try:
                data = await self.http.json(url)
            except WikimediaError as exc:
                if exc.status == 404:
                    continue
                raise
            try:
                ranking = Ranking.model_validate(data["items"][0])
                actual = date(int(ranking.year), int(ranking.month), int(ranking.day))
            except (
                ValidationError,
                KeyError,
                TypeError,
                IndexError,
                ValueError,
            ) as exc:
                raise WikimediaError("Invalid pageviews ranking") from exc
            if day != actual or not ranking.articles:
                raise WikimediaError("Unexpected ranking date or empty ranking")
            return day, ranking
        raise WikimediaError("No published daily ranking in last seven days")
