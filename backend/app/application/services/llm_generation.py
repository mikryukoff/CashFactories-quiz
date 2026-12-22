"""LLM selects a package from grounded, typed question candidates."""

import asyncio
from collections import Counter

from backend.app.application.exceptions import LLMGenerationError
from backend.app.domain.enums import QuestionType
from backend.app.domain.models.normalized_materials import NormalizedSnapshot
from backend.app.domain.models.question_candidate import QuestionCandidate
from backend.app.domain.question_deduplication import deduplicate_candidates
from backend.app.domain.quiz_generation import (
    PACKAGE_SIZE,
    GeneratedQuiz,
    InsufficientMaterials,
    QuizPackage,
    generate_candidates,
)
from backend.app.infrastructure.clients.llm import (
    LLMClientError,
    OpenAICompatibleClient,
)


def _selection_data(
    snapshot: NormalizedSnapshot, candidates: tuple[QuestionCandidate, ...]
) -> dict[str, object]:
    evidence_ids = {key for candidate in candidates for key in candidate.evidence_ids}
    return {
        "topic": snapshot.topic.title,
        "candidates": [
            {
                "question_id": candidate.id,
                "question": candidate.text,
                "type": candidate.type,
                "difficulty": candidate.difficulty,
                "correct_option_id": candidate.correct_option_id,
                "answer": next(
                    option.text
                    for option in candidate.options
                    if option.id == candidate.correct_option_id
                ),
                "evidence_ids": candidate.evidence_ids,
            }
            for candidate in candidates
        ],
        "evidence": [
            {"id": item.id, "excerpt": item.excerpt}
            for item in snapshot.evidence
            if item.id in evidence_ids
        ],
    }


class LLMGenerator:
    def __init__(self, client: OpenAICompatibleClient) -> None:
        self.client = client

    async def generate(self, snapshot: NormalizedSnapshot, *, seed: int) -> QuizPackage:
        candidates = deduplicate_candidates(
            await asyncio.to_thread(generate_candidates, snapshot, seed=seed)
        )
        counts = Counter(candidate.type for candidate in candidates)
        if len(candidates) < PACKAGE_SIZE or set(counts) != set(QuestionType):
            raise InsufficientMaterials(
                counts[QuestionType.MULTIPLE_CHOICE], counts[QuestionType.IMAGE_GUESS]
            )
        try:
            selection = await self.client.select(_selection_data(snapshot, candidates))
        except LLMClientError as exc:
            raise LLMGenerationError(exc.reason) from None
        available = {candidate.id: candidate for candidate in candidates}
        quizzes = []
        selected_ids = set()
        selected_types = set()
        for variant, selected_quiz in enumerate(selection.quizzes, 1):
            questions = []
            for selected in selected_quiz.questions:
                candidate = available.get(selected.question_id)
                if candidate is None:
                    raise LLMGenerationError("unknown_question")
                if candidate.id in selected_ids:
                    raise LLMGenerationError("invalid_package")
                if selected.correct_option_id != candidate.correct_option_id:
                    raise LLMGenerationError("invalid_answer")
                if sorted(selected.evidence_ids) != sorted(candidate.evidence_ids):
                    raise LLMGenerationError("invalid_evidence")
                selected_ids.add(candidate.id)
                selected_types.add(candidate.type)
                questions.append(candidate)
            quizzes.append(GeneratedQuiz(variant, tuple(questions)))
        if selected_types != set(QuestionType):
            raise LLMGenerationError("invalid_package")
        return QuizPackage(snapshot.topic.id, tuple(quizzes))
