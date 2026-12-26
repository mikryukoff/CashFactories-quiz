"""Reproducible audit of real packages. Live runs require disposable MySQL."""

import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path

from backend.app.application.services.material_provider import WikimediaProvider
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import MaterialsBundle
from backend.app.domain.question_deduplication import knowledge_key
from backend.app.domain.quiz_generation import generate_candidates, generate_package
from backend.app.domain.quiz_validation import validate_package
from backend.app.infrastructure.files.wikimedia_archive import index, verify


def audit(b: MaterialsBundle, reviewed: dict[str, str]) -> str:
    verify(b, b.topic.id, reviewed)
    sn = normalize_materials(b).snapshot
    candidates = generate_candidates(sn)
    package = generate_package(sn, seed=42)
    assert package == generate_package(sn, seed=42)
    alternative = generate_package(sn, seed=73)
    assert alternative != package
    for version in (package, alternative):
        validate_package(version, sn)
        all_questions = [q for quiz in version.quizzes for q in quiz.questions]
        assert len(version.quizzes) == 5 and all(
            len(v.questions) == 5 for v in version.quizzes
        )
        assert len({knowledge_key(q) for q in all_questions}) == 25
        assert {int(q.difficulty) for q in all_questions} == {1, 2, 3}
        assert len({q.type for q in all_questions}) == 2
        for q in all_questions:
            assert q.explanation and q.evidence_ids
            assert len({o.text.casefold() for o in q.options}) == 4
            assert sum(o.id == q.correct_option_id for o in q.options) == 1
            if q.image:
                image = q.image.source
                assert (
                    image.license in ("Public domain", "CC0")
                    and reviewed[image.entity_id] == image.sha256
                )
    proofs = {e.id: e for e in b.evidence}
    questions = [q for quiz in package.quizzes for q in quiz.questions]
    stats = Counter(q.type.value for q in questions)
    lines = [
        f"## {b.topic.title}",
        "",
        "Снимок "
        + b.topic.id
        + f", ревизия {b.origin.revision}. Фактов {len(b.facts)}, "
        f"после нормализации {len(sn.facts)}, кандидатов {len(candidates)}, "
        f"целей {len({knowledge_key(c) for c in candidates})}, "
        f"визуальных вопросов {stats['image_guess']}.",
        "",
    ]
    for quiz in package.quizzes:
        lines.extend(
            [
                f"### Викторина {quiz.variant}",
                "",
                "| Вопрос | Варианты | Верный ответ | Доказательства |",
                "|---|---|---|---|",
            ]
        )
        for q in quiz.questions:
            choices = " · ".join(o.text for o in q.options)
            answer = next(o.text for o in q.options if o.id == q.correct_option_id)
            links = []
            for k in sorted(q.evidence_ids):
                e = proofs[k]
                if k.startswith("entity:"):
                    continue
                links.append(f"[{k.split(':', 1)[-1]}]({e.locator})")
                ref = dict(e.references[0])
                if "inverse" in ref:
                    links.append(f"[обратная связь]({ref['url']})")
            lines.append(
                f"| {q.text} | {choices} | **{answer}** | {' · '.join(links)} |"
            )
        lines.append("")
    return "\n".join(lines)


async def offline() -> str:
    provider = WikimediaProvider()
    reports = []
    reviewed = index()["portraits"]
    for topic in await provider.list_topics():
        b = await provider.load(topic.id)
        for image in b.images:
            await provider.read_image(image)
        reports.append(audit(b, reviewed))
    return "\n".join(reports)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = "# Реальные материалы Wikimedia · offline · seed 42\n\n" + asyncio.run(
        offline()
    )
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        sys.stdout.write(report)
