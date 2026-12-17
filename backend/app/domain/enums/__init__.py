from enum import IntEnum, StrEnum


class SourceType(StrEnum):
    ARTICLE = "article"
    FACT = "fact"
    IMAGE = "image"


class SourceStatus(StrEnum):
    READY = "ready"
    FAILED = "failed"


class GenerationStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class GenerationStage(StrEnum):
    FETCHING_SOURCES = "fetching_sources"
    LOADING_MEDIA = "loading_media"
    EXTRACTING_FACTS = "extracting_facts"
    GENERATING_QUESTIONS = "generating_questions"
    VALIDATING_QUESTIONS = "validating_questions"
    SAVING_RESULTS = "saving_results"


class GeneratorType(StrEnum):
    RULES = "rules"
    LLM = "llm"


class QuizStatus(StrEnum):
    DRAFT = "draft"
    READY = "ready"


class QuestionType(StrEnum):
    MULTIPLE_CHOICE = "multiple_choice"
    IMAGE_GUESS = "image_guess"


class Difficulty(IntEnum):
    EASY = 1
    MEDIUM = 2
    HARD = 3


class AttemptStatus(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"


class AdaptationEventType(StrEnum):
    ANSWER = "answer"
    RESET = "reset"
