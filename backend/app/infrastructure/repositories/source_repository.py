import hashlib
import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.infrastructure.db.models.catalog import SourceORM


class SourceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, entity: SourceORM) -> SourceORM:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_by_id(self, entity_id: int) -> SourceORM | None:
        return await self._session.get(SourceORM, entity_id)

    async def get_many(
        self, ids: set[int], *, for_update: bool = False
    ) -> dict[int, SourceORM]:
        stmt = select(SourceORM).where(SourceORM.id.in_(ids)).order_by(SourceORM.id)
        if for_update:
            stmt = stmt.with_for_update(read=True).execution_options(
                populate_existing=True
            )
        return {row.id: row for row in await self._session.scalars(stmt)}

    async def add_versions(
        self, topic_id: int, sources: list[SourceORM]
    ) -> list[SourceORM]:
        """Caller holds the topic row lock for the enclosing transaction."""
        saved = {
            row.source_metadata.get("fingerprint"): row
            for row in await self.list_for_topic(topic_id)
            if row.source_metadata.get("fingerprint")
        }
        result = []
        for source in sources:
            if source.topic_id != topic_id:
                raise ValueError("Source belongs to another topic")
            document = json.dumps(
                [
                    source.type.value,
                    source.title,
                    source.url,
                    source.content,
                    source.license,
                    source.author,
                    source.media_path,
                    source.source_metadata,
                ],
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            fingerprint = hashlib.sha256(document.encode()).hexdigest()
            existing = saved.get(fingerprint)
            if existing is None:
                source.source_metadata = {
                    **source.source_metadata,
                    "fingerprint": fingerprint,
                }
                existing = await self.add(source)
                saved[fingerprint] = existing
            result.append(existing)
        return result

    async def list_for_topic(self, topic_id: int) -> list[SourceORM]:
        result = await self._session.scalars(
            select(SourceORM).where(SourceORM.topic_id == topic_id)
        )
        # MySQL filesort can exceed sort_buffer_size on a single snapshot JSON.
        # This method already materializes all versions for the topic.
        return sorted(result, key=lambda row: (row.fetched_at, row.id))
