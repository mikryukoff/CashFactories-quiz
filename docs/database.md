# Схема базы данных QuizFactory

Сверено в I09 с ORM и Alembic head 9c51750b6e02. Оба check после
установки и повторного upgrade не выявили расхождений. В I08R схема
сохранена. Для live-статьи sources.metadata содержит snapshot и
snapshot_hash. Версии различаются по fingerprint под блокировкой темы,
исторические question_sources продолжают ссылаться на прежние строки.
Архивные темы используют offline:ru, сетевые wiki:ru, учебные synthetic.

Итерация I01 добавляет 11 таблиц к схеме Common. Ревизия Alembic
`02da6bf7287c` следует за `e2bfbaf7bfd5`. Таблицы `users`, `audit_log`,
`auth_grants`, `login_windows` сохраняют прежнюю структуру.
I05 добавляет ревизию `2579824376d9`, вводящую `quizzes.revision`.
Существующие строки draft и ready получают revision=1.
I06 добавляет ревизию `9c51750b6e02` для контекста попытки, preview и
защиты от повторного создания. Существующие попытки сохраняются.

## Типы и общие соглашения

Каждая новая таблица наследует от `Base` поля `id INT AUTO_INCREMENT PRIMARY KEY`
и `created_at DATETIME NOT NULL`. Время хранится в UTC без часового пояса,
как в Common. ORM заполняет `created_at` и `updated_at` и обновляет
`updated_at` при изменениях строк, где это поле предусмотрено.
Все перечисленные ниже поля обязательны, кроме явно обозначенных `NULL`.
`FK` означает внешний ключ на `id INT` указанной таблицы.
Логические поля хранятся в MySQL как `BOOL` (TINYINT).
Статусы и типы сохраняются как VARCHAR с регистрозависимым CHECK на допустимые
значения, даже если сортировка MySQL нечувствительна к регистру.
Дефолты указаны для ORM, миграция не задаёт серверные DEFAULT.

## Каталог и генерация

| Таблица | Назначение | Поля и типы (кроме общих) |
|---|---|---|
| topics | Популярные темы | external_id VARCHAR(255), title VARCHAR(255), description TEXT, category VARCHAR(100), source_url TEXT, image_url TEXT NULL, popularity_value BIGINT, popularity_rank INT, popularity_date DATE, fetched_at DATETIME |
| sources | Полученные материалы и доказательства | topic_id FK topics, type VARCHAR(7), title VARCHAR(255), url TEXT, content TEXT NULL, media_path VARCHAR(1024) NULL, license VARCHAR(255) NULL, author TEXT NULL, metadata JSON, status VARCHAR(6), fetched_at DATETIME |
| generation_jobs | Состояние задания генерации | topic_id FK topics, user_id FK users, request_id VARCHAR(64), status VARCHAR(9), stage VARCHAR(20) NULL, progress INT, generator_type VARCHAR(5), retry_count INT, error_message TEXT NULL, started_at DATETIME NULL, finished_at DATETIME NULL |
| quizzes | Варианты викторин | topic_id FK topics, generation_job_id FK generation_jobs, title VARCHAR(255), description TEXT, variant INT, status VARCHAR(5), revision INT, updated_at DATETIME |
| questions | Редактируемые вопросы | quiz_id FK quizzes, image_source_id FK sources NULL, text TEXT, explanation TEXT, type VARCHAR(15), difficulty INT, position INT, revision INT, is_reviewed BOOL, updated_at DATETIME |
| question_options | Варианты ответа | question_id FK questions, text TEXT, is_correct BOOL, position INT |
| question_sources | Доказательная база вопроса | question_id FK questions, source_id FK sources, evidence TEXT |

В `topics.external_id` записывается идентификатор с префиксом пространства
источника (например, `wiki:ru:12345`), в I02 используется pageid Wikipedia.
Рейтинг начинается с 1, число просмотров неотрицательно.
Тип источника — article/fact/image, статус — ready/failed.
В Python колонка `sources.metadata` доступна как `source_metadata`;
JSON должен быть объектом. При обновлении источников сохраняются версии
материалов отдельными строками. TEXT в MySQL ограничен 65 535 байтами,
поэтому I02 ограничивает текст 60 000 байтами UTF-8. Хеш версии хранится
в metadata.fingerprint; повтор идентичного материала не создаёт новую строку.

Задание по умолчанию pending, stage NULL, progress 0, retry_count 0,
generator_type rules. Статусы pending/running/completed/failed, генераторы
rules/llm. Этапы fetching_sources, loading_media, extracting_facts,
generating_questions, validating_questions, saving_results.
Прогресс 0–100, число повторов ≥ 0. Уникальный request_id обеспечивает
основу идемпотентности. Сценарий повторного запуска относится к I04.

Викторина по умолчанию draft, допустимы draft/ready. Вариант 1–5,
revision ≥ 1 (по умолчанию 1), используется для optimistic concurrency.
Вопрос имеет механику multiple_choice/image_guess, сложность 1–3,
позицию 1–5, revision ≥ 1 (по умолчанию 1), is_reviewed по умолчанию false.
Позиции вариантов ответа 1–4. Связь question_sources хранит evidence,
на которое опирается ответ.

## Прохождение и адаптация

| Таблица | Назначение | Поля и типы (кроме общих) |
|---|---|---|
| attempts | Попытки игрока | quiz_id FK quizzes, user_id FK users, status VARCHAR(9), score INT, max_score INT, started_at DATETIME, completed_at DATETIME NULL, request_id VARCHAR(36) NULL, preview BOOL, quiz_title VARCHAR(255) NULL, quiz_revision INT NULL, topic_id FK topics NULL |
| attempt_questions | Снимки и ответы | attempt_id FK attempts, question_id FK questions, question_revision INT, question_snapshot JSON, selected_option_id INT NULL, is_correct BOOL NULL, difficulty INT, shown_position INT NULL, answered_at DATETIME NULL |
| adaptation_profiles | Состояние сложности по пользователю и теме | user_id FK users, topic_id FK topics, difficulty_level INT, correct_streak INT, incorrect_streak INT, total_answers INT, correct_answers INT, updated_at DATETIME |
| adaptation_events | История адаптации | profile_id FK adaptation_profiles, attempt_question_id FK attempt_questions NULL, event_type VARCHAR(6), old_difficulty INT, new_difficulty INT, reason TEXT |

Попытка начинается в active с score 0, max_score 5 и текущим UTC started_at.
Статус active требует completed_at NULL, completed требует дату завершения.
CHECK обеспечивает 0 ≤ score ≤ max_score и max_score ≥ 1.
Новые попытки имеют request_id, историческое название, ревизию, topic_id
и max_score=5 (CHECK ck_attempt_context). Preview хранится явно. Для
существующих записей до I06 миграция оставляет исторический контекст NULL
и устанавливает preview=false. Актуальная редакция не используется для
восстановления исторического контекста. Downgrade удаляет новые
поля и ограничения, сохраняет исходные записи и JSON-снимки.

Снимок хранит вопрос на момент старта попытки. `question_revision` ≥ 1,
`difficulty` 1–3. JSON-объект содержит текст, тип, сложность, изображение,
варианты со стабильными ID внутри снимка, правильный ID, объяснение и данные
об источниках. Снимок принадлежит backend и сохраняется единожды при старте.
Ответ хранит `selected_option_id` из JSON и не имеет FK на question_options.
Это позволяет заменить варианты в актуальном вопросе и сохранить ответ
старой попытки. До ответа все три поля selected_option_id, is_correct и
answered_at равны NULL. После ответа заполнены все три и shown_position.
Позиция показа NULL до выдачи или 1–5. Уникальность позиции предотвращает
двойное назначение номера, MySQL разрешает несколько NULL.

Профиль создаётся с difficulty_level 2 и нулевыми счётчиками.
CHECK ограничивает сложность 1–3, correct_answers диапазоном 0–total_answers
и серии диапазоном 0–1. Одновременно активна максимум одна серия.
События answer/reset фиксируют прежнюю и новую сложности 1–3 и причину.
Уникальность attempt_question_id позволяет сохранять максимум одно событие
ответа на снимок. Для reset поле NULL, поэтому сбросов может быть несколько.
Сброс возвращает уровень 2 и обнуляет счётчики с сохранением событий и попыток.
I07 использует существующую схему без миграции и пересчёта старых ответов.

## Уникальность и индексы

Каждый PK индексирован. Составной UNIQUE также служит индексом для FK,
если соответствующий столбец стоит первым. Отдельные индексы по этим FK
не дублируются.

| Таблица | UNIQUE | Дополнительные индексы |
|---|---|---|
| topics | external_id | (popularity_date, popularity_rank) |
| sources | — | topic_id |
| generation_jobs | request_id | topic_id, user_id, (status, created_at) |
| quizzes | (generation_job_id, variant) | topic_id |
| questions | (quiz_id, position) | image_source_id |
| question_options | (question_id, position) | — |
| question_sources | (question_id, source_id) | source_id |
| attempts | (user_id, request_id) | quiz_id, topic_id, (user_id, started_at) |
| attempt_questions | (attempt_id, question_id), (attempt_id, shown_position) | question_id |
| adaptation_profiles | (user_id, topic_id) | topic_id |
| adaptation_events | attempt_question_id | (profile_id, created_at) |

Все новые FK используют ON DELETE RESTRICT. Удаление темы, источника,
задания, вопроса, викторины, пользователя, попытки или профиля с зависимыми
записями блокируется. Прямое удаление отдельной незадействованной записи
допускается схемой. Исторические данные и материалы следует сохранять
в сервисах, в том числе файлы, на которые ссылается снимок. Удаление
question_options после правки допустимо, поскольку исторический ID
ответа хранится в JSON.

## ER-диаграмма

```mermaid
erDiagram
    USERS ||--o{ GENERATION_JOBS : requests
    USERS ||--o{ ATTEMPTS : plays
    USERS ||--o{ ADAPTATION_PROFILES : owns
    TOPICS ||--o{ SOURCES : contains
    TOPICS ||--o{ GENERATION_JOBS : generates
    TOPICS ||--o{ QUIZZES : groups
    TOPICS o|--o{ ATTEMPTS : historical_topic
    TOPICS ||--o{ ADAPTATION_PROFILES : tracks
    GENERATION_JOBS ||--o{ QUIZZES : produces
    QUIZZES ||--o{ QUESTIONS : contains
    QUIZZES ||--o{ ATTEMPTS : played_in
    SOURCES o|--o{ QUESTIONS : image
    QUESTIONS ||--o{ QUESTION_OPTIONS : offers
    QUESTIONS ||--o{ QUESTION_SOURCES : cites
    SOURCES ||--o{ QUESTION_SOURCES : supports
    ATTEMPTS ||--o{ ATTEMPT_QUESTIONS : snapshots
    QUESTIONS ||--o{ ATTEMPT_QUESTIONS : version_of
    ADAPTATION_PROFILES ||--o{ ADAPTATION_EVENTS : records
    ATTEMPT_QUESTIONS o|--o| ADAPTATION_EVENTS : influences
```

## Транзакции и бизнес-инварианты

Шесть репозиториев используют AsyncSession и flush, граница commit/rollback
остаётся у DbSession либо отдельной транзакции фонового сценария. Чтение
изменяемых job, quiz, question, attempt, attempt_question и профиля
поддерживает `for_update=True`, который получает блокировку строки и
обновляет значения из БД. Блокировка действительна до окончания транзакции.
При первом ответе на уникальную пару user/topic выполняется MySQL
`INSERT ... ON DUPLICATE KEY UPDATE id = id`, затем `SELECT ... FOR UPDATE`.
Так конкурентный ответ получает актуальное состояние при REPEATABLE READ.
Порядок блокировок в игре — attempt → attempt_questions → adaptation_profile.
Сброс блокирует только профиль и записывает событие без связи с вопросом.
См. [контракт адаптации](adaptation.md).

I01 проверяет локальные инварианты в доменных dataclass и ограничения строк
в БД. Межстрочные и сценарные проверки выполняются в соответствующей
итерации внутри одной транзакции:

- I03 и I05 — ровно четыре различных варианта с одним правильным ответом
  через `validate_options`, полный набор из пяти вопросов, пакет из пяти
  викторин, наличие evidence, тип изображения и принадлежность источников
  теме викторины. I05 блокирует сначала викторину, затем вопрос, проверяет
  revision, сохраняет варианты, evidence и редакторский аудит атомарно.
- I04 — переходы статусов, timestamps, повтор задания и соответствие темы
  задания теме викторины.
- I06 — принадлежность попытки игроку и вопросов викторине, полный и
  неизменяемый набор JSON-снимков, принадлежность selected_option_id
  снимку, отсутствие повторного ответа, score и безопасная выдача клиенту.
  Создание блокирует quiz → attempt → questions/options/sources.
  Next и answer блокируют attempt → attempt_questions. Пятый ответ в
  той же транзакции устанавливает completed и completed_at. История
  фильтруется в MySQL по владельцу, preview=false и контексту I06.
- I07 — атомарное изменение попытки, профиля и события по ответу,
  соответствие пользователя и темы, сброс серий и выбор следующего вопроса.

CHECK и FK ограничивают форму данных. Они не проверяют содержимое фактов,
полноту JSON-снимка, неизменяемость JSON при произвольном SQL UPDATE или
число связанных строк. Эти гарантии требуют транзакционной бизнес-логики.
Прикладных операций удаления истории и изменения сохранённых снимков
репозитории I01 не предоставляют.
