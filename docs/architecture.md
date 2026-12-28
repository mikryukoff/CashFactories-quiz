# Архитектура QuizFactory

Common предоставляет конфигурацию, JWT-сессии, роли, аудит, обработку ошибок,
асинхронные сессии SQLAlchemy и миграции. Статические ES-модули в frontend/js
используют один origin с FastAPI. Отдельная сборка клиента не нужна.

```mermaid
flowchart LR
 UI[Браузер] -->|REST и cookie| API[FastAPI api]
 API --> App[application]
 App --> D[domain]
 App --> Repo[infrastructure repositories]
 Repo --> DB[(MySQL)]
 App --> Clients[Wikimedia HTTP]
 App --> Files[Архив и медиа]
 Worker[Worker lifespan] --> App
```

В backend/app слой api проверяет схемы и доступ. application задаёт
транзакционные границы. domain содержит чистые правила. infrastructure
реализует клиенты, файлы и репозитории. Конкретные зависимости собираются
в main.py. Таблицы и связи показаны в [ER](database.md).

## От темы к публикации

```mermaid
sequenceDiagram
 participant E as Редактор
 participant T as TopicService
 participant DB as MySQL
 participant W as Worker
 participant P as MaterialsProvider
 E->>T: Обновить каталог
 T->>T: Pageviews, Wikipedia, Wikidata, Commons или локальные данные
 T->>DB: Версии источников
 E->>DB: Через API создать job с request_id
 W->>DB: Захватить задание
 W->>P: Загрузить снимок и медиа
 P-->>W: MaterialsBundle
 W->>W: Нормализация, генерация, validate_package
 W->>DB: Одна транзакция для пяти draft и статуса
 E->>DB: Через API сверить revision, проверить и опубликовать
```

TopicMaterials выбирает FixtureProvider либо WikimediaProvider по ID.
Внешние запросы выполняются вне транзакций. Проверяются SHA-256, лицензия,
происхождение, ревизии и семантическая уникальность. Fingerprint даёт
повторное использование совпадающих версий. Связи question_sources
сохраняют доказательства. При отказе записывается ошибка отдельной
транзакцией. [Повторы](generation_jobs.md) и [редактор](quiz_editor.md).

## Игра и адаптация

```mermaid
sequenceDiagram
 participant U as Игрок
 participant A as API и сервисы
 participant M as MySQL
 U->>A: Начать опубликованную игру
 A->>M: Снимок пяти вопросов
 loop До пяти принятых ответов
 A->>M: Выбрать ближайшую сложность и закрепить позицию
 A-->>U: Варианты и приватное изображение
 U->>A: Ответ
 A->>M: Ответ, балл и событие адаптации атомарно
 A-->>U: Проверка и объяснение
 end
 U->>A: Запросить историю
 A-->>U: Результат из сохранённой версии
```

Проверяется владелец попытки. Повтор ответа не начисляет второй балл.
Предпросмотр отделён от пользовательской истории. [Игра](gameplay.md)
и [профиль](adaptation.md).
