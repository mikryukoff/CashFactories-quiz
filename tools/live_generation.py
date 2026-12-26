"""Live acceptance entry point invoked by tools.check_mysql --live-ranks."""

import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from backend.app.application.jobs.service import GenerationJobService
from backend.app.application.jobs.worker import GenerationWorker
from backend.app.application.services.generation_service import GenerationService
from backend.app.application.services.topic_service import (
    SourceUnavailableError,
    TopicService,
)
from backend.app.config import get_config
from backend.app.domain.models.materials import eligible_title
from backend.app.infrastructure.clients.http import (
    WikimediaHTTP,
    collection_budget,
    create_http_client,
)
from backend.app.infrastructure.db.database import close_database, get_session_factory
from backend.app.infrastructure.db.models import UserORM
from backend.app.infrastructure.files.wikimedia_archive import index
from tools.real_audit import audit


class SessionHTTP(WikimediaHTTP):
    """Replay identical GETs within this run only, including the upsert check."""

    async def get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        media: bool = False,
        max_bytes: int = 8_000_000,
    ) -> tuple[bytes, str]:
        key = (url, tuple(sorted((params or {}).items())), media, max_bytes)
        if key not in self.responses:
            self.responses[key] = await super().get(
                url, params=params, media=media, max_bytes=max_bytes
            )
        return self.responses[key]

    def start(self) -> None:
        self.responses: dict[tuple, tuple[bytes, str]] = {}


async def run(ranks: list[int], root: Path) -> None:
    os.environ.update(DATA_BASE_PATH=str(root), LLM_ENABLED="false", LLM_API_KEY="")
    db = get_config().database
    if (
        (db.host, db.db_name, db.user, db.db_port)
        != (
            "127.0.0.1",
            "common_test",
            "common_test",
            int(os.environ["COMMON_TEST_PORT"]),
        )
        or db.password != os.environ["COMMON_TEST_PASSWORD"]
        or db.db_port in (3306, 3317)
        or not 1 <= len(ranks) <= 4
    ):
        raise RuntimeError("Use tools.check_mysql --live-ranks with disposable MySQL")
    async with get_session_factory().begin() as session:
        user = UserORM(username=uuid4().hex, password_hash="unusable")
        session.add(user)
        await session.flush()
        uid = user.id
    async with create_http_client() as client:
        http = SessionHTTP(client)
        http.start()
        service = TopicService(http)
        with collection_budget() as count:
            day, ranking = await service.ranking.latest(datetime.now(UTC).date())
        rejected = sum(not eligible_title(e.article) for e in ranking.articles)
        sys.stdout.write(f"Ranking {day}, filtered {rejected}, GET {count.requests}\n")
        for rank in ranks:
            try:
                with collection_budget() as budget:
                    rows = await service.refresh(6, rank=rank)
            except SourceUnavailableError as exc:
                sys.stdout.write(
                    f"Rank {rank} unavailable: {exc.message}, GET {budget.requests}\n"
                )
                continue
            for row in rows:
                sys.stdout.write(f"Rank {rank}: {row.title} ({row.category})\n")
            topic = rows[0]
            for row in rows:
                sources = await service.list_sources(row.id)
                if any(s.source_metadata.get("snapshot") for s in sources):
                    topic = row
                    break
            assert any(
                e.views == topic.popularity_value
                and e.rank == topic.popularity_rank == rank
                for e in ranking.articles
            )
            assert day == topic.popularity_date
            old = [s.id for s in await service.list_sources(topic.id)]
            with collection_budget() as repeat:
                refreshed = await service.refresh(6, rank=rank)
            assert repeat.requests == 0 and [x.id for x in refreshed] == [
                x.id for x in rows
            ]
            assert old == [s.id for s in await service.list_sources(topic.id)]
            sys.stdout.write(
                f"{topic.title} rank={rank} views={topic.popularity_value}, "
                f"GET={budget.requests}, bytes={budget.size}, rows={len(old)}\n"
            )
            jobs = GenerationJobService()
            job = await jobs.submit(topic.id, uid, uuid4().hex)
            worker = GenerationWorker(GenerationService(service.real, root / "media"))
            assert await worker.run_once()
            result = await jobs.status(job.job.id, uid)
            if not result.quizzes:
                sys.stdout.write(f"Rejected: {result.job.error_message}\n")
                continue
            assert len(result.quizzes) == 5
            b = await service.real.load(topic.external_id)
            report = audit(b, index()["portraits"])
            path = Path(f"docs/live_{day}_{topic.external_id.split(':')[-1]}.md")
            await asyncio.to_thread(
                path.write_text,
                f"# Wikimedia · {day} · seed 42\n\n" + report,
                encoding="utf-8",
            )
            sys.stdout.write(
                f"{topic.category} validated, MySQL job {job.job.id}, {path}\n"
            )


async def main() -> None:
    with TemporaryDirectory() as tmp:
        try:
            await run([int(r) for r in sys.argv[1:]], Path(tmp))
        finally:
            await close_database()


if __name__ == "__main__":
    asyncio.run(main())
