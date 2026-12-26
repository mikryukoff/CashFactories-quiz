from backend.app.application.services.source_service import Material, MaterialReport
from backend.app.domain.enums import SourceType
from backend.app.domain.models.facts import best_statements
from backend.app.infrastructure.clients.commons import CommonsClient
from backend.app.infrastructure.clients.dto import Entity
from backend.app.infrastructure.clients.http import WikimediaError, safe_url
from backend.app.infrastructure.files.wikimedia_media import (
    WikimediaMediaStore,
    attribution,
)


class MediaService:
    def __init__(self, commons: CommonsClient, store: WikimediaMediaStore) -> None:
        self.commons = commons
        self.store = store

    async def add_images(
        self, report: MaterialReport, root_id: str, *, portraits: set[str] | None = None
    ) -> None:
        for entity in report.entities:
            if portraits is None or entity.id in portraits:
                await self._add_entity_images(
                    report, entity, root_id, portrait=portraits is not None
                )

    async def _add_entity_images(
        self,
        report: MaterialReport,
        entity: Entity,
        root_id: str,
        *,
        portrait: bool = False,
    ) -> None:
        statements = entity.claims.get("P18", [])
        if not isinstance(statements, list):
            report.rejected["image_invalid_claim"] += 1
            return
        count = 0
        for statement in best_statements(statements)[:2]:
            if count >= 2:
                break
            snak = statement.get("mainsnak")
            qualifiers = statement.get("qualifiers", {})
            if (
                not isinstance(snak, dict)
                or not isinstance(qualifiers, dict)
                or set(qualifiers) - {"P585", "P2096"}
                or snak.get("property") != "P18"
                or not str(statement.get("id", "")).upper().startswith(entity.id + "$")
                or snak.get("datatype") != "commonsMedia"
                or snak.get("snaktype") != "value"
            ):
                report.rejected["image_invalid_claim"] += 1
                continue
            dv = snak.get("datavalue")
            filename = (
                dv.get("value")
                if isinstance(dv, dict) and dv.get("type") == "string"
                else None
            )
            if (
                not isinstance(filename, str)
                or not filename
                or len(filename) > 255
                or "|" in filename
            ):
                report.rejected["image_invalid_filename"] += 1
                continue
            try:
                info = await self.commons.image(filename)
                if info is None:
                    raise WikimediaError("Commons file missing")
                safe_url(info.descriptionurl, {"commons.wikimedia.org"})
                safe_url(info.url, {"upload.wikimedia.org"})
                license_name, author, license_url, credit = attribution(info)
                if portrait and (
                    license_name not in {"CC0", "Public domain"}
                    or not info.pageid
                    or not info.lastrevid
                ):
                    raise WikimediaError("Unusable portrait rights or revision")
                local, mime, width, height = await self.store.download(info)
            except WikimediaError as exc:
                report.rejected[f"image: {exc}"] += 1
                continue
            report.materials.append(
                Material(
                    SourceType.IMAGE,
                    filename[:255],
                    info.descriptionurl,
                    None,
                    {
                        "root_entity_id": root_id,
                        "entity_id": entity.id,
                        "statement_id": statement.get("id"),
                        "rank": statement.get("rank"),
                        "entity_revision": entity.lastrevid,
                        "path": list(report.paths.get(entity.id, ())),
                        "references": statement.get("references", []),
                        "commons_page_id": info.pageid,
                        "commons_revision": info.lastrevid,
                        "attribution_required": license_name
                        not in {"Public domain", "CC0"},
                        "property_id": "P18",
                        "qualifiers": qualifiers,
                        "image_url": info.url,
                        "download_url": info.thumburl or info.url,
                        "url": f"/media/{local}",
                        "license_url": license_url,
                        "attribution": credit,
                        "width": width,
                        "height": height,
                        "reported_width": info.thumbwidth or info.width,
                        "reported_height": info.thumbheight or info.height,
                        "mime": mime,
                        "original_width": info.width,
                        "original_height": info.height,
                        "original_mime": info.mime,
                        "commons_sha1": info.sha1,
                        "sha256": local.split(".")[0],
                    },
                    license_name,
                    author,
                    local,
                )
            )
            count += 1
            if portrait:
                return
        if not count:
            report.rejected["entity_without_usable_image"] += 1
