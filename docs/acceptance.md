# Приёмка QuizFactory

Источник А — [общие правила](https://docs.google.com/document/d/1YoCen8CVpeS45NbXASsnOuIoo9UelAm6/edit), Б — [Фабрика опросников](https://docs.google.com/document/d/1TEgMjH_wLQVdGTpiEmL8n_KHgE0XZ_V8/edit).
Номера параграфов относятся к [спецификации](SPECIFICATION.md).
В таблице указаны файлы из backend/tests или сценарии tools.

| ID и источник | Требование | Статус | Компонент | Доказательство и граница |
|---|---|---|---|---|
| А1 §2–6 | Прототип Common | выполнено | FastAPI, слои backend/app | tests/architecture и журнал I00 |
| Б1 §7 | Популярность, источник и дата | выполнено | PageviewsClient, topics.js | [рейтинг и GET](real_generation.md), 27.12.2026 №573 Диана, 1238 просмотров, 5 черновиков |
| Б2 §7 | Выбор, текст, медиа и версии | выполнено | TopicService, MediaService | browser_smoke --real, test_wikimedia_http.py |
| Б3 §8 | Пять различных игр по пять вопросов | выполнено | quiz_generation, quiz_validation | real_audit, 25 целей на пригодную тему |
| Б4 §8,12 | Текст и распознавание | выполнено | text_generation, image_generation | test_image_generation.py, browser_smoke |
| Б5 §12–13 | Ответы, результат и история | выполнено | attempts, question_sources | test_gameplay_mysql.py, снимки сохраняют старые ответы |
| Б6 §11 | Правка вопроса и ответа, готовность, публикация | выполнено | редактор и revision | test_quiz_editor_mysql.py, test_gameplay_mysql.py, новое прохождение |
| Б7 А2 §14 | Влияние игрока и сброс | выполнено | difficulty_policy, adaptation_profiles | browser_smoke, [правила](adaptation.md), меняется порядок |
| Б8 §8 | Проверяемость фактов | выполнено | wikimedia_evidence | [125 строк](real_generation.md), проверка в пределах источников |
| Б9 §9 | Ошибка этапа, повтор генерации и медиа | выполнено | worker, generation.js, player.js | browser_smoke, test_generation_mysql.py |
| А3 §8,18 | Без подписки, архив и демо | выполнено | TopicMaterials | check_generation --real-offline и --synthetic |
| А4 §8 | Дополнительная LLM | частично | адаптер LLM | test_llm_generation.py, только mock |
| Б10 §15–16 | REST, роли, сессии | выполнено | api/routers, security | OpenAPI, test_gameplay_mysql.py, browser_smoke |
| Б11 §17 | Экраны редактора и игрока, загрузка, ошибки, пустые состояния | выполнено | frontend | browser_smoke desktop и mobile |
| А5 §10,19–20 | Docker, uv, MySQL, миграции | выполнено | Compose и Alembic | check_mysql, browser_smoke |
| А6 §21 | CI и порог покрытия | выполнено | ci.yml | [GitHub Actions №52298413929](https://github.com/mikryukoff/CashFactories-quiz/actions/runs/52298413929), checks и mysql успешны, 532 теста, 87,12% в CI и 87,15% локально при пороге 80% |
| А7 §22 | Инструкция, решения и экраны | выполнено | README и docs | [снимки Chromium](frontend.md#скриншоты), 2 режима запуска |
| А8 §23 | Оригинальные диалоги | выполнено | [экспорт](ai-history/README.md) | 5 сессий, отсечка на I09.7 |
| А9 §24–27 | Этапы и передача исходников | выполнено | [План](IMPLEMENTATION_PLAN.md) | 55/55 (100%), исходники опубликованы на GitHub в коммите [587cae4](https://github.com/mikryukoff/CashFactories-quiz/commit/587cae44806398e1fff2ebf92a165d9941b9431c) |
| Б12 | Публичный игровой сервер | не применимо | локальная публикация | внешнее размещение необязательно |

Б3 не задаёт конкретных категорий или доли поддерживаемых страниц.
Реальные пакеты охватывают даты, родителей и портреты. В TopicService
нужен P31=Q5 и совпадение корня либо прямой связи с реестром портретов.
Фиксированного списка корневых тем нет. Для новых семей нужен просмотр
портрета и добавление пары QID и SHA-256 в verified/index.json.
Для архива добавляются также проверенный JSON и файлы. Доменный генератор
при этом не меняется. Иные предметные области требуют новых правил
подтверждения. Непригодная тема получает объяснение в материалах и
диагностируемый отказ worker без подстановки демо.
