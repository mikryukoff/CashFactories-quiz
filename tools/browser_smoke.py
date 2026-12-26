"""Exercise the static UI with real cookies, FastAPI, worker and MySQL."""

import argparse
import asyncio
import json
import os
import secrets
import sys
from pathlib import Path

from playwright.async_api import Page, Response, Route, async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


class Demo:
    real = False

    def __init__(self, page: Page, url: str, shots: Path | None) -> None:
        self.page = page
        self.url = url
        self.shots = shots
        self.errors: list[str] = []
        self.mobile = page.viewport_size == {"width": 390, "height": 844}
        self.widths = [(320, 720), (390, 844), (1280, 720), (1440, 900)]
        page.on(
            "console",
            lambda msg: (
                self.errors.append(msg.text)
                if msg.type == "error" and "Failed to load resource" not in msg.text
                else None
            ),
        )
        self.requests: list[str] = []
        self.questions: list[dict] = []

        async def record(response: Response) -> None:
            if response.url.endswith("/next") and response.ok:
                self.questions.append(await response.json())

        page.on("response", record)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("request", lambda req: self.requests.append(req.url))
        page.set_default_timeout(10000)

    async def click(self, name: str) -> None:
        await self.page.get_by_text(name, exact=True).first.click()

    async def visible(self, name: str) -> None:
        await self.page.get_by_text(name, exact=True).first.wait_for()

    async def capture(self, name: str) -> None:
        page = self.page
        viewport = page.viewport_size
        assert viewport
        if not self.mobile:
            for width, height in self.widths:
                await page.set_viewport_size({"width": width, "height": height})
                overflow = await page.evaluate("""() => Array.from(
                    document.querySelectorAll('button, a, input, select, textarea')
                ).filter(node => {
                    const box = node.getBoundingClientRect();
                    return box.width && (box.left < -1 || box.right > innerWidth+1);
                }).map(node => node.tagName)""")
                assert not overflow, (name, width, overflow)
                assert await page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"
                ), (name, width)
            await page.set_viewport_size(viewport)
        await page.evaluate("window.scrollTo(0,0)")
        assert await page.evaluate(
            "document.documentElement.scrollWidth <= innerWidth"
        ), name
        if self.shots and (not self.mobile or name == "image_guess"):
            if self.mobile:
                name = "mobile"
            assert not await page.locator("output").count()
            assert not await page.locator("input[type=password]").evaluate_all(
                "fields=>fields.some(field=>field.value)"
            )
            await page.screenshot(path=self.shots / f"{name}.png", full_page=True)

    async def login(self, name: str, password: str) -> None:
        await self.page.get_by_label("Логин").fill(name)
        await self.page.get_by_label("Пароль", exact=True).fill(password)
        await self.page.keyboard.press("Enter")

    async def unsafe_content(self) -> None:
        page = self.page
        payload = "<img src=x onerror=window.injected=1>"
        snapshot = ROOT / "backend/fixtures/wikimedia/materials.json"
        article = json.loads(snapshot.read_text(encoding="utf-8"))["topics"][0][
            "materials"
        ][0]
        assert await page.evaluate(
            """async source => {
            const {sourceCard} = await import('/js/topics.js');
            const node = sourceCard({...source, status:"ready",
                source_metadata:source.metadata});
            document.querySelector("main").append(node);
            const ok = node.innerText.includes(source.author)
                && node.innerText.includes(source.license)
                && node.querySelector("a").href === source.url
                && node.querySelector("a").relList.contains("noopener");
            node.remove();
            return ok;
        }""",
            article,
        )
        await page.goto(self.url + "#topic/invalid")
        await self.visible("Страница недоступна")
        await page.goto(self.url + "#topics")
        await self.click("Демо")
        await self.visible("Загрузить демо")
        await self.click("Загрузить демо")
        await self.visible("Материалы обновлены.")

        async def poisoned(route: Route) -> None:
            response = await route.fetch()
            data = await response.json()
            data[0].update(title=payload, description=payload, image_url="javascript:x")
            await route.fulfill(response=response, json=data)

        await page.route("**/api/topics?*", poisoned, times=1)
        await page.reload()
        await expect(page.locator(".topic").first).to_contain_text(payload)
        assert not await page.locator(".topic img").count()
        await page.route(
            "**/refresh?*",
            lambda route: route.fulfill(
                status=503, json={"message": "Ошибка " + payload}
            ),
            times=1,
        )
        await self.click("Загрузить демо")
        await expect(page.locator("#notice")).to_contain_text(payload)
        await page.goto(self.url + "#topic/1")
        await self.visible("Моя сложность")
        await page.context.clear_cookies(name="access_token")
        count = self.requests.count(self.url + "auth/refresh")
        await page.evaluate("""async () => {
            const {api} = await import('/js/api.js');
            await Promise.all([api('/auth/me'),api('/api/topics')]);
        }""")
        assert self.requests.count(self.url + "auth/refresh") == count + 1
        await page.route("**/sources", poisoned, times=1)
        await self.click("Материалы")
        await page.locator(".source").first.wait_for()
        await page.evaluate("""async () => {
            const {external, el} = await import('/js/ui.js');
            const {feedback} = await import('/js/feedback.js');
            const payload = '<img src=x onerror=window.injected=1>';
            const panel = feedback({explanation: payload, sources: [
                {title: payload, url:'javascript:alert(1)', evidence: payload}
            ]});
            if (panel.querySelector('img,a') || external('data:text/html,x','x')
                || el('h1','',payload).querySelector('img')) throw Error('unsafe');
        }""")
        assert not await page.locator("img[src=x],a[href^='javascript:']").count()
        assert not await page.evaluate("Boolean(window.injected)")
        await self.click("Темы")
        await self.click("Wikimedia")
        await page.route(
            "**/refresh?*",
            lambda route: route.fulfill(
                status=503, json={"error": "source_unavailable"}
            ),
            times=1,
        )
        await self.click("Обновить темы")
        await self.visible("Открыть демо")
        await expect(page.get_by_role("button", name="Wikimedia")).to_have_attribute(
            "aria-pressed", "true"
        )

    async def revision(self) -> None:
        page = self.page
        field = page.get_by_label("Вопрос", exact=True)
        original = await field.input_value()
        await field.fill("<script>window.injected=1</script>")
        page.once("dialog", lambda dialog: dialog.dismiss())
        await self.click("История")
        await expect(field).to_have_value("<script>window.injected=1</script>")
        await page.wait_for_url("**/#edit/*")
        quiz_id = page.url.split("/")[-1]
        api = self.url + "api/"
        quiz = await (await page.request.get(api + "quizzes/" + quiz_id)).json()
        q = quiz["questions"][0]
        response = await page.request.patch(
            api + "questions/" + str(q["id"]),
            data={
                "expected_revision": q["revision"],
                "explanation": q["explanation"] + ".",
            },
        )
        assert response.ok
        await self.click("Сохранить")
        await self.visible("Загрузить актуальную версию")
        assert (await field.input_value()).startswith("<script>")
        page.once("dialog", lambda dialog: dialog.accept())
        await self.click("Загрузить актуальную версию")
        await expect(field).to_have_value(original)
        self.explanation = q["explanation"]

    async def change_options(self) -> None:
        page = self.page
        first = page.get_by_label("Вариант 1", exact=True)
        second = page.get_by_label("Вариант 2", exact=True)
        a, b = await first.input_value(), await second.input_value()
        for x, y, n in ((b, a, 2), (a, b, 1)):
            await first.fill(x)
            await second.fill(y)
            await page.get_by_label(f"Правильный ответ {n}").check()
            await self.click("Сохранить")
            await self.visible("Изменения сохранены.")
            await expect(first).to_have_value(x)
        await page.get_by_label("Механика").select_option("image_guess")
        image = page.get_by_role("combobox", name="Изображение", exact=True)
        await image.select_option(index=1)
        await page.locator(".editor-form img:visible").first.wait_for()
        await page.get_by_label("Механика").select_option("multiple_choice")
        await self.click("Сохранить")
        await self.visible("Изменения сохранены.")

    async def evidence(self) -> None:
        page = self.page
        await page.get_by_text("Доказательства (", exact=False).first.click()
        entries = page.locator(".evidence")
        count = await entries.count()
        await self.click("Добавить доказательство")
        await expect(entries).to_have_count(count + 1)
        await entries.last.get_by_text("Удалить привязку").click()
        await entries.first.get_by_text("Изучить источник").click()
        quote = entries.first.get_by_label("Цитата")
        await quote.fill(await quote.input_value() + " ")
        await self.click("Сохранить")
        await self.visible("Изменения сохранены.")

    async def drop_reply(self, pattern: str, button: str, retry: str) -> None:
        page = self.page
        posted = []

        async def intercept(route: Route) -> None:
            posted.append(route.request.post_data_json)
            if len(posted) == 1:
                assert (await route.fetch()).ok
                await route.abort()
            else:
                await route.continue_()

        await page.route(pattern, intercept)
        await page.get_by_text(button, exact=True).first.evaluate(
            "node=>{node.click();node.click()}"
        )
        await expect(page.locator("#notice")).to_contain_text("Нет ответа")
        assert len(posted) == 1
        if pattern.endswith("/answers"):
            assert not await page.locator(".option:enabled").count()
        async with page.expect_response(pattern):
            await self.click(retry)
        await page.unroute(pattern, intercept)
        assert len(posted) == 2 and posted[0] == posted[1]

    async def lost_start(self) -> None:
        await self.drop_reply("**/quizzes/*/attempts", "Пройти", "Повторить запуск")

    async def lost_answer(self) -> None:
        await self.drop_reply("**/answers", "Ответить", "Повторить отправку")

    async def inspect_questions(self) -> None:
        assert len(self.questions) >= 5
        for question in self.questions:
            assert set(question) == {
                "attempt_id",
                "attempt_question_id",
                "position",
                "total_questions",
                "answered_questions",
                "score",
                "max_score",
                "text",
                "mechanic",
                "difficulty",
                "options",
                "image_url",
                "status",
            }
            assert all(set(o) == {"id", "text"} for o in question["options"])
        assert not await self.page.evaluate("localStorage.length")

    async def expired(self) -> None:
        page = self.page
        await self.click("Пройти")
        await self.visible("Вопрос 1 из 5")
        await page.context.set_offline(True)
        await page.locator(".option").first.click()
        await self.click("Ответить")
        await expect(page.locator("#notice")).to_contain_text("Нет ответа")
        await page.context.set_offline(False)
        await page.context.clear_cookies()
        await self.click("Повторить отправку")
        await self.visible("Сессия истекла. Войдите снова.")
        assert not await page.locator(".game").count()
        await self.login(*self.player_login)
        await self.click("Восстановить ответ")
        await self.visible("Следующий вопрос")

    async def author(self) -> None:
        page = self.page
        await self.click("Архив" if self.real else "Демо")
        await self.click("Загрузить архив" if self.real else "Загрузить демо")
        await self.visible("Материалы обновлены.")
        await expect(page.locator(".topic")).to_have_count(3)
        await page.reload()
        await self.visible("Моцарт, Вольфганг Амадей" if self.real else "Арель Венн")
        await self.capture("topics")
        await self.click("Материалы")
        await page.get_by_role("button", name="Факты").click()
        await page.locator(".source").first.wait_for()
        await page.get_by_role("button", name="Изображения").click()
        await page.locator(".source-image").first.evaluate("img=>img.decode()")
        await self.capture("materials")
        await page.locator("main").get_by_text("Генерация", exact=True).click()
        async with page.expect_response("**/generate") as submitted:
            await self.click("Создать 5 викторин")
        job = await (await submitted.value).json()
        assert job["generator_type"] == "rules"
        await page.wait_for_url("**/#job/*")
        await page.reload()
        await page.get_by_text("Пакет создан").wait_for(timeout=30000)
        await expect(page.get_by_text("Редактировать", exact=True)).to_have_count(5)
        await self.capture("generation")
        for anchor in await page.get_by_text("Редактировать", exact=True).all():
            route = await anchor.get_attribute("href")
            assert route
            quiz_id = route.split("/")[-1]
            quiz = await page.request.get(self.url + "api/quizzes/" + quiz_id)
            data = await quiz.json()
            assert data["status"] == "draft" and len(data["questions"]) == 5
        await self.click("Редактировать")
        await self.revision()
        await self.click("Описание")
        await page.get_by_label("Название", exact=True).fill(
            "Семья Моцарта" if self.real else "Мир Ареля Венна"
        )
        await self.click("Сохранить")
        await self.visible("Изменения сохранены.")
        await self.click("1")
        field = page.get_by_label("Объяснение")
        text = self.explanation
        await field.fill(text)
        await self.click("Сохранить")
        await self.visible("Изменения сохранены.")
        await page.reload()
        await expect(field).to_have_value(text)
        await self.capture("editor")
        await self.evidence()
        if not self.real:
            await self.change_options()
        for i in range(5):
            await self.click("Подтвердить проверку")
            await self.visible(f"Проверено {i + 1} из 5")
        history = self.url + "api/attempts"
        before = await (await page.request.get(history)).json()
        await self.click("Предпросмотр")
        await self.play(preview=True)
        await self.click("К редактору")
        await self.click("Опубликовать")
        await self.visible("Викторина опубликована.")
        await self.click("История")
        await self.visible("Всего — " + str(before["total"]))
        assert before == await (await page.request.get(history)).json()

    async def play(self, *, preview: bool) -> None:
        page = self.page
        kinds = set()
        for index in range(5):
            await self.visible(f"Вопрос {index + 1} из 5")
            if index == 0:
                original = await page.locator("h1").inner_text()
                await page.reload()
                await expect(page.locator("h1")).to_have_text(original)
            await expect(page.locator(".option")).to_have_count(4)
            assert not await page.locator(".proof,.feedback,.correct").count()
            image = page.locator(".question-image")
            kind = "multiple_choice"
            if await image.count():
                await image.evaluate("img=>img.decode()")
                assert await image.get_attribute("alt") == "Изображение к вопросу"
                assert not await image.get_attribute("title")
                assert await image.evaluate(
                    r"img=>/^\/api\/attempts\/\d+\/questions\/\d+\/image$/"
                    ".test(img.getAttribute('src'))"
                )
                kind = "image_guess"
            assert not await page.locator(
                ".game [data-answer], .game [title], .game [hidden]"
            ).count()
            assert not await page.locator(".game a[href^='http']").count()
            await page.locator(".option").first.click()
            if not preview and kind not in kinds:
                await self.capture(kind)
            kinds.add(kind)
            if not preview and index == 0:
                await self.lost_answer()
            elif not preview and index == 1:
                await page.context.clear_cookies(name="access_token")
                await self.click("Ответить")
                await self.visible("Сессия обновлена. Повторите действие.")
                await self.click("Повторить отправку")
            else:
                await self.click("Ответить")
            await expect(page.locator(".correct")).to_have_count(1)
            await expect(page.locator(".option:enabled")).to_have_count(0)
            await self.click(
                "Следующий вопрос" if index < 4 else "Посмотреть результат"
            )
        assert kinds == {"multiple_choice", "image_guess"}
        await page.locator(".result").wait_for()
        await expect(page.locator("#screen > details")).to_have_count(
            5 if preview else 6
        )
        assert bool(await page.locator(".proof").count())
        if not preview:
            await self.capture("result")

    async def player(self, name: str, temp: str) -> None:
        page = self.page
        await self.login(name, temp)
        password = secrets.token_hex(16) + "Az!9"
        await page.get_by_label("Новый пароль", exact=True).fill(password)
        await page.get_by_label("Повторите пароль").fill(password)
        await self.click("Сменить пароль")
        await self.visible("Пароль изменён. Войдите с новым паролем.")
        self.player_login = (name, password)
        await self.login(name, password)
        await self.visible("Выйти")
        assert not await page.get_by_text("Генерация", exact=True).count()
        await page.goto(self.url + "#edit/1")
        await self.visible("Страница недоступна")
        await self.click("Темы")
        await self.click("Архив" if self.real else "Демо")
        await self.click("Открыть тему")
        await self.lost_start()
        await self.visible("Вопрос 1 из 5")
        await self.click("История")
        await page.get_by_label("Состояние").select_option("active")
        await self.click("Продолжить")
        await self.play(preview=False)
        await self.inspect_questions()
        score = await page.locator(".total").inner_text()
        await self.click("История")
        await self.click("Результат")
        await expect(page.locator(".total")).to_have_text(score)
        await page.locator("main").get_by_text("Сложность", exact=True).click()
        await expect(page.locator(".event")).to_have_count(5)
        await self.capture("adaptation")
        if self.real:
            self.saved_score = score
            return
        await expect(page.locator(".events")).to_contain_text("→")
        page.once("dialog", lambda dialog: dialog.accept())
        await self.click("Сбросить профиль")
        await self.visible("Сброс профиля")
        await expect(page.locator(".stats strong").first).to_have_text("0")
        await self.click("История")
        await self.click("Результат")
        await expect(page.locator(".total")).to_have_text(score)
        await self.expired()
        assert not any(
            "/sources" in url
            or "/api/questions/" in url
            or ("/api/quizzes/" in url and not url.endswith("/attempts"))
            for url in self.requests
        )

    async def run(self, password: str) -> None:
        page = self.page
        await page.goto(self.url)
        await self.visible("Войти")
        await self.capture("login")
        await page.keyboard.press("Tab")
        assert await page.locator("input:focus-visible").count() == 1
        await self.login("admin", password)
        await self.visible("Выйти")
        if not self.real:
            await self.unsafe_content()
        await self.author()
        await self.click("+ Игрок")
        name = "demo" + secrets.token_hex(5)
        await page.get_by_label("Логин игрока").fill(name)
        await self.click("Создать игрока")
        temp = await page.locator("output").inner_text()
        await self.click("Выйти")
        await self.visible("Войти")
        assert await page.evaluate(
            "sessionStorage.length===0 && localStorage.length===0"
        )
        assert all(url.startswith(self.url) for url in self.requests)
        self.requests.clear()
        self.questions.clear()
        await self.player(name, temp)
        await self.click("Выйти")
        await self.visible("Войти")
        assert all(url.startswith(self.url) for url in self.requests)
        assert not self.errors, self.errors


async def browser(url: str, password: str, shots: Path | None = None) -> None:
    async with async_playwright() as pw:
        chromium = await pw.chromium.launch()
        page = await chromium.new_page(viewport={"width": 1440, "height": 900})
        try:
            for path in ("/health", "/ready", "/docs", "/openapi.json"):
                response = await page.request.get(url.rstrip("/") + path)
                assert response.ok
                if path == "/docs":
                    assert "SwaggerUIBundle" in await response.text()
            for folder in ("js", "css"):
                for asset in (ROOT / "frontend" / folder).glob(f"*.{folder}"):
                    response = await page.request.get(url + folder + "/" + asset.name)
                    assert response.ok
                    assert (await response.text()).splitlines() == (
                        asset.read_text(encoding="utf-8").splitlines()
                    )
            await Demo(page, url, shots).run(password)
            mobile = await chromium.new_page(
                viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
            )
            await Demo(mobile, url, shots).run(password)
        finally:
            await chromium.close()


async def retry_job(url: str, password: str) -> None:
    async with async_playwright() as pw:
        chromium = await pw.chromium.launch()
        page = await chromium.new_page()
        demo = Demo(page, url, None)
        try:
            await page.goto(url)
            await demo.login("admin", password)
            await demo.click("Демо")
            await demo.click("Открыть тему")
            await page.locator("main").get_by_text("Генерация", exact=True).click()
            await page.get_by_label("Генератор").select_option("llm")
            await demo.drop_reply(
                "**/generate", "Создать 5 викторин", "Повторить запрос"
            )
            await demo.visible("Сбой генерации")
            await expect(page.locator(".panel")).to_contain_text("LLM provider")
            original = page.url
            await page.get_by_label("Повторить с генератором").select_option("rules")
            async with page.expect_response("**/retry") as repeated:
                await demo.click("Повторить задание")
            response = await repeated.value
            assert response.request.post_data_json == {
                "expected_retry_count": 0,
                "generator_type": "rules",
            }
            assert (await response.json())["retry_count"] == 1
            await demo.visible("Пакет создан")
            assert original == page.url
            await expect(page.get_by_text("Редактировать", exact=True)).to_have_count(5)
            assert not demo.errors, demo.errors
        finally:
            await chromium.close()


async def check(shots: Path | None, *, real: bool = False) -> None:
    project = "qa-ui-" + secrets.token_hex(6)
    password = secrets.token_hex(24) + "Az9!"
    env = os.environ.copy()
    for key in (
        "DB_PASSWORD",
        "DB_ROOT_PASSWORD",
        "JWT_REFRESH_SECRET",
        "JWT_ACCESS_SECRET",
        "JWT_CHANGE_PASSWORD_SECRET",
        "FILE_ENCRYPTION_KEY",
    ):
        env[key] = secrets.token_hex(32)
    env.update(
        BOOTSTRAP_ADMIN_USERNAME="admin",
        BOOTSTRAP_ADMIN_PASSWORD=password,
        BOOTSTRAP_ENABLED="true",
        ENVIRONMENT="development",
        LOGIN_ATTEMPTS_LIMIT="50",
        LOG_BODY_ENABLED="false",
        LOG_VERBOSE_HTTP="false",
        MYSQL_HOST_PORT="33929",
        BACKEND_HOST_PORT="18929",
        LLM_ENABLED="false",
        LLM_API_KEY="",
        LLM_BASE_URL="http://127.0.0.1:1/v1",
        LLM_MODEL="unavailable",
    )
    url = "http://127.0.0.1:18929/"
    # Docker DNS still resolves the db service. Block external DNS and HTTP.
    override = b"""services:
  backend:
    dns: 127.0.0.1
    environment:
      HTTPS_PROXY: http://127.0.0.1:1
      HTTP_PROXY: http://127.0.0.1:1
      NO_PROXY: localhost,127.0.0.1,db
"""

    async def compose(*args: str) -> None:
        process = await asyncio.create_subprocess_exec(
            "docker",
            "compose",
            "--env-file",
            ".env.example",
            "-p",
            project,
            "-f",
            "docker-compose.yml",
            "-f",
            "-",
            *args,
            cwd=ROOT,
            env=env,
            stdin=asyncio.subprocess.PIPE,
        )
        await process.communicate(override)
        if process.returncode:
            raise RuntimeError(f"Compose failed in {project}")

    try:
        await compose("up", "-d", "--build", "--wait")
        await compose(
            "exec", "-T", "backend", "alembic", "-c", "backend/alembic.ini", "check"
        )
        if real:
            async with async_playwright() as pw:
                chromium = await pw.chromium.launch()
                page = await chromium.new_page(viewport={"width": 1440, "height": 900})
                scenario = Demo(page, url, shots)
                scenario.real = True
                await scenario.run(password)
                await compose(
                    "up", "-d", "--force-recreate", "--no-deps", "--wait", "backend"
                )
                await page.goto(url)
                await scenario.login(*scenario.player_login)
                await scenario.click("История")
                await scenario.click("Результат")
                await expect(page.locator(".total")).to_have_text(scenario.saved_score)
                await page.locator("main").get_by_text("Сложность", exact=True).click()
                await expect(page.locator(".event")).to_have_count(5)
                assert not scenario.errors
                sys.stdout.write(
                    "Real offline and backend restart passed. "
                    f"Score {scenario.saved_score}\n"
                )
                await chromium.close()
            return
        await browser(url, password, shots)
        sys.stdout.write("Desktop and mobile demo passed.\n")
        env["LLM_ENABLED"] = "true"
        await compose("up", "-d", "--no-deps", "--wait", "backend")
        await retry_job(url, password)
        sys.stdout.write("Failed LLM job and retry with rules passed.\n")
    finally:
        await compose("down", "--volumes", "--rmi", "local")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--real", action="store_true")
    args = parser.parse_args()
    asyncio.run(check(args.screenshots, real=args.real))
