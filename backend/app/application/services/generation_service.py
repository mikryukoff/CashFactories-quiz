"""Generate, validate and persist a complete rule-based draft package."""

from collections.abc import Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.application.exceptions import (
    ConflictError,
    InsufficientGenerationMaterialsError,
    InvalidGeneratedPackageError,
    NotFoundError,
)
from backend.app.domain.enums import GeneratorType, QuizStatus, SourceStatus
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import MaterialsProvider
from backend.app.domain.models.normalized_materials import NormalizedSnapshot
from backend.app.domain.quiz_generation import (
    InsufficientMaterials,
    QuizPackage,
    generate_package,
)
from backend.app.domain.quiz_validation import PackageValidationError, validate_package
from backend.app.infrastructure.clients.http import WikimediaError
from backend.app.infrastructure.db.database import get_session_factory
from backend.app.infrastructure.db.models.catalog import (
    QuestionOptionORM,
    QuestionORM,
    QuestionSourceORM,
    QuizORM,
    SourceORM,
    TopicORM,
)
from backend.app.infrastructure.files.wikimedia_media import store_material_image
from backend.app.infrastructure.repositories.generation_job_repository import (
    GenerationJobRepository,
)
from backend.app.infrastructure.repositories.quiz_repository import QuizRepository
from backend.app.infrastructure.repositories.source_repository import SourceRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository


def _json_value(value: object) -> object:
    """Serialize immutable evidence mappings and exact quantities into JSON."""
    if isinstance(value, Mapping):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    return value


class GenerationService:
    def __init__(self, provider: MaterialsProvider, media_root: Path) -> None:
        self.provider = provider
        self.media_root = media_root

    async def generate(self, job_id: int, *, seed: int = 42) -> tuple[int, ...]:
        """Own the transaction. The job lifecycle is managed by the caller."""
        async with get_session_factory().begin() as session:
            job = await GenerationJobRepository(session).get_by_id(
                job_id, for_update=True
            )
            if job is None:
                raise NotFoundError("Generation job not found")
            if job.generator_type != GeneratorType.RULES:
                raise ConflictError("Generation job requires another generator")
            quizzes = QuizRepository(session)
            topic = await TopicRepository(session).get_by_id(
                job.topic_id, for_update=True
            )
            if topic is None:
                raise NotFoundError("Generation topic not found")
            if await quizzes.list_for_job(job_id):
                raise ConflictError("Generation job already has a package")
            bundle = await self.provider.load(topic.external_id)
            if bundle.topic.id != topic.external_id:
                raise InvalidGeneratedPackageError("Materials belong to another topic")
            snapshot = normalize_materials(bundle).snapshot
            try:
                package = generate_package(snapshot, seed=seed)
                validate_package(package, snapshot)
            except InsufficientMaterials as exc:
                raise InsufficientGenerationMaterialsError(
                    str(exc),
                    details={
                        "text_count": exc.text_count,
                        "image_count": exc.image_count,
                    },
                ) from exc
            except PackageValidationError as exc:
                raise InvalidGeneratedPackageError(
                    str(exc),
                    details={"reason": exc.code, "question_id": exc.question_id},
                ) from exc
            evidence = await self._save_sources(session, topic, snapshot, package)
            return await self._save_quizzes(quizzes, topic, job_id, package, evidence)

    async def _save_sources(
        self,
        session: AsyncSession,
        topic: TopicORM,
        snapshot: NormalizedSnapshot,
        package: QuizPackage,
    ) -> dict[str, SourceORM]:
        questions = tuple(q for quiz in package.quizzes for q in quiz.questions)
        used = {key for question in questions for key in question.evidence_ids}
        used.update(
            key
            for question in questions
            for option in question.options
            for key in option.provenance.evidence_ids
        )
        image_metadata: dict[str, tuple[str, dict]] = {}
        for question in questions:
            if question.image is None:
                continue
            image = question.image.source
            data = await self.provider.read_image(image)
            try:
                filename = await store_material_image(self.media_root, image, data)
            except WikimediaError as exc:
                raise InvalidGeneratedPackageError("Invalid material image") from exc
            for key in image.evidence_ids:
                image_metadata[key] = (filename, asdict(image))

        now = datetime.now(UTC).replace(tzinfo=None)
        entities = {entity.id: entity for entity in snapshot.entities}
        proofs = [proof for proof in snapshot.evidence if proof.id in used]
        rows = []
        for proof in proofs:
            entity = entities[proof.subject_id]
            metadata: dict[str, object] = {
                "origin": asdict(snapshot.origin),
                "schema_version": snapshot.schema_version,
                "material_evidence_id": proof.id,
                "subject_id": proof.subject_id,
                "revision": proof.revision,
                "references": _json_value(proof.references),
                "entity": asdict(entity),
                "facts": _json_value(
                    [
                        asdict(fact)
                        for fact in snapshot.facts
                        if proof.id in fact.evidence_ids
                    ]
                ),
            }
            media_path = None
            license_name, author = proof.license, proof.author
            if proof.id in image_metadata:
                media_path, image_data = image_metadata[proof.id]
                metadata["image"] = image_data
                metadata["url"] = f"/media/{media_path}"
                metadata["sha256"] = image_data["sha256"]
                license_name, author = image_data["license"], image_data["author"]
            rows.append(
                SourceORM(
                    topic_id=topic.id,
                    type=proof.source_type,
                    title=entity.label[:255],
                    url=proof.locator,
                    content=proof.excerpt,
                    media_path=media_path,
                    license=license_name,
                    author=author,
                    source_metadata=metadata,
                    status=SourceStatus.READY,
                    fetched_at=now,
                )
            )
        saved = await SourceRepository(session).add_versions(topic.id, rows)
        return {proof.id: row for proof, row in zip(proofs, saved, strict=True)}

    async def _save_quizzes(
        self,
        repository: QuizRepository,
        topic: TopicORM,
        job_id: int,
        package: QuizPackage,
        evidence: dict[str, SourceORM],
    ) -> tuple[int, ...]:
        quiz_ids = []
        for variant in package.quizzes:
            quiz = await repository.add(
                QuizORM(
                    topic_id=topic.id,
                    generation_job_id=job_id,
                    title=f"{topic.title[:235]} — {variant.variant}",
                    description=topic.description,
                    variant=variant.variant,
                    status=QuizStatus.DRAFT,
                )
            )
            quiz_ids.append(quiz.id)
            for position, candidate in enumerate(variant.questions, 1):
                image_id = (
                    evidence[candidate.image.source.evidence_ids[0]].id
                    if candidate.image is not None
                    else None
                )
                question = await repository.add_question(
                    QuestionORM(
                        quiz_id=quiz.id,
                        image_source_id=image_id,
                        text=candidate.text,
                        explanation=candidate.explanation,
                        type=candidate.type,
                        difficulty=int(candidate.difficulty),
                        position=position,
                        revision=1,
                        is_reviewed=False,
                    )
                )
                for index, option in enumerate(candidate.options, 1):
                    await repository.add_option(
                        QuestionOptionORM(
                            question_id=question.id,
                            text=option.text,
                            is_correct=option.id == candidate.correct_option_id,
                            position=index,
                        )
                    )
                for key in candidate.evidence_ids:
                    source = evidence[key]
                    assert source.content is not None
                    await repository.add_source(
                        QuestionSourceORM(
                            question_id=question.id,
                            source_id=source.id,
                            evidence=source.content,
                        )
                    )
        return tuple(quiz_ids)
