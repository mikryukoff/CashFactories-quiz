"""Compose five diversified quizzes from rule-based candidates."""

from collections import Counter
from dataclasses import dataclass
from random import Random

from backend.app.domain.enums import QuestionType
from backend.app.domain.image_generation import generate_image_candidates
from backend.app.domain.models.normalized_materials import NormalizedSnapshot
from backend.app.domain.models.question_candidate import QuestionCandidate
from backend.app.domain.question_deduplication import deduplicate_candidates
from backend.app.domain.text_generation import generate_text_candidates

QUIZ_COUNT = 5
QUESTIONS_PER_QUIZ = 5
PACKAGE_SIZE = QUIZ_COUNT * QUESTIONS_PER_QUIZ


@dataclass(frozen=True, slots=True)
class GeneratedQuiz:
    variant: int
    questions: tuple[QuestionCandidate, ...]


@dataclass(frozen=True, slots=True)
class QuizPackage:
    topic_id: str
    quizzes: tuple[GeneratedQuiz, ...]


class InsufficientMaterials(ValueError):
    def __init__(self, text_count: int, image_count: int) -> None:
        self.text_count = text_count
        self.image_count = image_count
        super().__init__(
            f"Need {PACKAGE_SIZE} distinct questions including both mechanics; "
            f"available: {text_count} text, {image_count} image"
        )


def compose_package(
    topic_id: str, candidates: tuple[QuestionCandidate, ...], *, seed: int = 42
) -> QuizPackage:
    if any(candidate.topic_id != topic_id for candidate in candidates):
        raise ValueError("Candidates must belong to the selected topic")
    unique = list(deduplicate_candidates(candidates))
    Random(seed).shuffle(unique)
    images = [c for c in unique if c.type == QuestionType.IMAGE_GUESS]
    texts = [c for c in unique if c.type == QuestionType.MULTIPLE_CHOICE]
    if not images or not texts or len(images) + len(texts) < PACKAGE_SIZE:
        raise InsufficientMaterials(len(texts), len(images))

    # Spread visual questions over variants, using more than five when text
    # materials cannot fill the remaining places. Preserve both mechanics.
    image_count = min(len(images), PACKAGE_SIZE - 1, max(5, PACKAGE_SIZE - len(texts)))
    levels: Counter[int] = Counter()
    quizzes: list[list[QuestionCandidate]] = [[] for _ in range(QUIZ_COUNT)]
    for pool, count in ((images, image_count), (texts, PACKAGE_SIZE - image_count)):
        for _ in range(count):
            candidate = min(pool, key=lambda c: levels[c.difficulty])
            pool.remove(candidate)
            target = min(
                (quiz for quiz in quizzes if len(quiz) < QUESTIONS_PER_QUIZ),
                key=lambda quiz: (
                    sum(q.difficulty == candidate.difficulty for q in quiz),
                    sum(q.type == candidate.type for q in quiz),
                    len(quiz),
                    sum(q.subject_id == candidate.subject_id for q in quiz),
                ),
            )
            target.append(candidate)
            levels[candidate.difficulty] += 1
    rng = Random(seed)
    for quiz in quizzes:
        rng.shuffle(quiz)
    return QuizPackage(
        topic_id,
        tuple(GeneratedQuiz(i, tuple(q)) for i, q in enumerate(quizzes, 1)),
    )


def generate_candidates(
    snapshot: NormalizedSnapshot, *, seed: int = 42
) -> tuple[QuestionCandidate, ...]:
    text = generate_text_candidates(snapshot, seed=seed)
    image = generate_image_candidates(snapshot, seed=seed)
    return (*text.candidates, *image.candidates)


def generate_package(snapshot: NormalizedSnapshot, *, seed: int = 42) -> QuizPackage:
    return compose_package(
        snapshot.topic.id, generate_candidates(snapshot, seed=seed), seed=seed
    )
