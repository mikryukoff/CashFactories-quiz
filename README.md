# QuizFactory

Основа Common (`web --jobs`) включает авторизацию,
администрирование и MySQL 8. Добавлены доменные сущности, репозитории
и 11 таблиц QuizFactory. Реализовано получение тем и материалов Wikimedia.
Генератор по правилам формирует проверенные пакеты из пяти викторин по пять
вопросов на синтетических материалах и атомарно сохраняет их в MySQL в статусе
`draft`. Фоновые задания, безопасный повтор и опциональная LLM-компоновка
реализованы в I04. Редакторские API, проверка и публикация викторин с
optimistic revision и аудитом реализованы в I05. В I06 добавлено прохождение
через API с неизменяемыми снимками, безопасной выдачей вопросов и изображений,
историей, результатами и редакторским preview.
См. [план](docs/IMPLEMENTATION_PLAN.md),
[схему БД](docs/database.md), [спецификацию](docs/SPECIFICATION.md)
и [правила](AGENTS.md). Настройка источников и demo-набор описаны в
[документации Wikimedia](docs/wikimedia.md).
Контракт поставщика и автономные синтетические материалы для разработки
генератора описаны в [materials_provider.md](docs/materials_provider.md).
Расширение реальных данных запланировано в [I08R](docs/REAL_DATA_BACKLOG.md).
Правила компоновки, проверки доказательств и сохранения пакетов описаны в
[generation.md](docs/generation.md).
Автономный запуск генерации через Swagger, статус задания, retry, конфигурация
LLM и ограничение одного обработчика описаны в [generation_jobs.md](docs/generation_jobs.md).
Редактирование, проверка, публикация и права через Swagger описаны в
[quiz_editor.md](docs/quiz_editor.md).
Прохождение с обеими механиками, контракты, примеры Swagger и ограничения
описаны в [gameplay.md](docs/gameplay.md).

## Локальный запуск

Генератор уже создал локальный `.env`. В свежем клоне скопируйте
`.env.example` в `.env` только при отсутствии файла. Замените оба пароля
MySQL, три секрета JWT, ключ шифрования и пароль администратора уникальными
случайными значениями. Для ключей используйте минимум 32 символа.
Для пароля администратора используйте от 12 символов с цифрами, спецсимволами
и буквами обоих регистров. Не добавляйте `.env` в Git.

```bash
docker compose up -d --build --wait
docker compose ps
```

Откройте [вход](http://127.0.0.1:8017/) или [Swagger](http://127.0.0.1:8017/docs).
Учётные данные первого администратора находятся в `BOOTSTRAP_ADMIN_USERNAME`
и `BOOTSTRAP_ADMIN_PASSWORD`. Проверки доступны по адресам
[/health](http://127.0.0.1:8017/health) и [/ready](http://127.0.0.1:8017/ready).
MySQL доступна на `127.0.0.1:3317`, внутри Compose на `db:3306`.
При включённом `RUN_MIGRATIONS` backend применяет миграции перед запуском.
Данные хранятся в томах `mysql_data` и `app_data`. Adminer на порту 8097
запускается отдельно через `docker compose --profile tools up -d adminer`.

Для запуска API на хосте нужны Python 3.13 и uv. Запустите только MySQL
и используйте тот же локальный `.env` с `DB_HOST=127.0.0.1` и `DB_PORT=3317`.

```bash
uv sync --locked --group dev
docker compose up -d db --wait
uv run alembic -c backend/alembic.ini upgrade head
uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

## Вход и безопасность

- Перед обновлением с `001_users_audit` сделайте резервную копию. Ревизия
  `e2bfbaf7bfd5` удаляет столбец `users.temporary_password`. Откат создаст
  пустой столбец. Хеши сохраняются. Старые JWT требуют повторного входа.
- `BOOTSTRAP_ENABLED=true` создаёт отсутствующего администратора.
  Существующие роль, статус и пароль при запуске сохраняются.
  Оставьте `BOOTSTRAP_ADMIN_RESET_PASSWORD_ON_START=false`.
  Для восстановления из доверенного терминала запустите
  `uv run python -m backend.scripts.manage reset-admin`. Команда меняет пароль
  существующей bootstrap-записи, активирует её, возвращает роль admin
  и отзывает сессии. Проверьте имя учётной записи перед выполнением.
- При создании пользователя временный пароль возвращается один раз.
  Вход с ним даёт `403` с `change_password_token`. Передайте его и новый
  пароль в `POST /auth/change-password`, затем войдите снова.
  В базовом интерфейсе Common форма смены пароля отсутствует.
  Для первого входа с временным паролем используйте обе операции в Swagger.
- JWT-пара связана с записью в MySQL. Refresh заменяет пару, logout отзывает
  сессию. Смена пароля, роли или активности отзывает все сессии пользователя.
  Настройте периодическую очистку самостоятельно через
  `uv run python -m backend.scripts.manage prune`.
- По умолчанию `FORCE_RELOGIN_ON_RESTART=false`. Для принудительного выхода
  при рестарте задайте `true`. В этом режиме всем процессам одного развёртывания
  нужен одинаковый `AUTH_RUNTIME_ID`, меняющийся при следующем развёртывании.
  Docker entrypoint даёт общий ID процессам одного контейнера.
- В production настройте HTTPS и `AUTH_COOKIE_SECURE=true`, выключите
  `LOG_BODY_ENABLED`, `LOG_VERBOSE_HTTP` и генератор паролей, если он не нужен.
  Для ключей используйте независимые криптографически случайные значения длиной
  минимум 32 символа. У bootstrap-пароля минимум 12 символов. Смена ключа
  шифрования файлов требует отдельного плана переноса данных.
- Список пользователей поддерживает `offset` и `limit` от 1 до 200 для
  размера страницы. По умолчанию возвращается 50 записей с позиции 0.


## Проверки

```bash
uv lock --check
uv run ruff check backend tools
uv run ruff format --check backend tools
uv run mypy
uv run python -m tools.sync_rules --check
uv run python -m tools.check_generation --synthetic --mechanic package
uv run python -m tools.check_generation --synthetic --negative --mechanic package
uv run pytest -q -m "not integration"
uv run python -m tools.check_mysql
```

Последняя команда запускает отдельную MySQL на порту 33617, проверяет
миграции и полный набор тестов с покрытием, затем удаляет временную БД.
