import {catalog, synthetic, sourceLabel} from "./topics.js";
import {badge, button, el, field, link, muted, row, select, stack} from "./ui.js";

const stages = new Map([
    ["fetching_sources", "Загрузка источников"],
    ["loading_media", "Загрузка медиа"],
    ["extracting_facts", "Извлечение фактов"],
    ["generating_questions", "Генерация вопросов"],
    ["validating_questions", "Проверка вопросов"],
    ["saving_results", "Сохранение"],
]);
const modes = [["rules", "По правилам"], ["llm", "LLM, если подключена"]];
const lastJob = ctx => "qf." + ctx.user.user_id + ".job";

export async function generate(ctx, id) {
    const last = sessionStorage.getItem(lastJob(ctx));
    const resume = last && link("Последнее задание", "job/" + last);
    if (!id) {
        await catalog(ctx, "generate");
        if (last && !ctx.signal.aborted) document.querySelector("#screen").prepend(resume);
        return;
    }
    const topic = await ctx.call("/api/topics/" + id);
    const back = row(link("‹ Выбрать тему", "generate"), resume);
    const key = "qf." + ctx.user.user_id + ".generate." + id;
    const pending = JSON.parse(sessionStorage.getItem(key));
    const mode = select(modes, pending?.generator_type);
    mode.disabled = Boolean(pending);
    const submit = button(pending ? "Повторить запрос" : "Создать 5 викторин", () => ctx.run(async () => {
        const data = JSON.parse(sessionStorage.getItem(key)) ||
            {request_id: crypto.randomUUID(), generator_type: mode.value};
        sessionStorage.setItem(key, JSON.stringify(data));
        submit.textContent = "Отправка…";
        const job = await ctx.call("/api/topics/" + id + "/generate", "POST", data);
        sessionStorage.removeItem(key);
        sessionStorage.setItem(lastJob(ctx), job.id);
        location.hash = "job/" + job.id;
    }, error => {
        mode.value = JSON.parse(sessionStorage.getItem(key)).generator_type;
        queueMicrotask(() => { mode.disabled = true; });
        submit.textContent = "Повторить запрос";
        ctx.message(error.message + " Повтор использует тот же запрос.", "error",
            button("Проверить параметры", ctx.reload, "quiet"));
        return true;
    }));
    ctx.show(back, row(badge(sourceLabel(topic)), muted(synthetic(topic) ? "Локальные материалы" : "Вопросы о биографии и семье по проверенным источникам")), el("h1", "", topic.title),
        el("div", "panel",
            el("h2", "", "Новый пакет"),
            muted("Пять черновиков по пять вопросов. Если LLM отключена, сервер применит правила."),
            field("Генератор", mode),
            pending && muted("Ответ на предыдущий запуск не получен. Повтор вернёт то же задание."),
            row(submit, pending && button("Начать новый запуск", () => {
                sessionStorage.removeItem(key);
                ctx.reload();
            }, "quiet"))));
}

export async function job(ctx, id) {
    const path = "/api/generation/" + id;
    const poll = async () => {
        const data = await ctx.call(path);
        const done = data.status === "completed";
        const failed = data.status === "failed";
        const title = {completed: "Пакет создан", failed: "Сбой генерации",
            pending: "В очереди", running: stages.get(data.stage) || "Обработка"}[data.status];
        const meter = Object.assign(el("progress"), {max: 100, value: data.progress});
        meter.setAttribute("aria-label", "Готовность");
        const steps = el("ol", "steps");
        const index = [...stages.keys()].indexOf(data.stage);
        [...stages.values()].forEach((label, i) => steps.append(el("li",
            done || i < index ? "done" : i === index ? "active" : "", label)));
        const panel = el("div", "panel",
            el("div", "spread", el("h2", "", title), badge(data.progress + "%")),
            meter, steps,
            muted("Генератор на сервере — " + (data.generator_type === "llm" ? "LLM" : "по правилам") +
                ". Повторов — " + data.retry_count));
        panel.setAttribute("role", "status");
        if (failed) {
            const mode = select(modes, data.generator_type);
            panel.append(el("p", "notice error", data.error_message?.startsWith("Insufficient") ? "Недостаточно проверенных материалов для 25 вопросов с обеими механиками. Обновите источники или выберите другую тему." : "Генерация прервана. Повторите запуск по правилам."),
                muted(data.error_message || "Задание остановлено."),
                field("Повторить с генератором", mode),
                row(button("Повторить задание", () => ctx.run(async () => {
                    await ctx.call(path + "/retry", "POST", {
                        expected_retry_count: data.retry_count, generator_type: mode.value,
                    });
                    ctx.reload();
                })), button("Проверить статус", ctx.reload, "quiet")));
        }
        const list = el("div", "package", data.quizzes.map(q => el("div", "panel spread",
            stack(el("h3", "", q.title), muted("Вариант " + q.variant +
                (q.status === "ready" ? " • Опубликована" : " • Черновик"))),
            link("Редактировать", "edit/" + q.id, "quiet"))));
        ctx.show(row(link("‹ К теме", "topic/" + data.topic_id), badge("Демо")),
            el("h1", "", "Генерация викторин"), panel, done && list,
            (done || failed) && link("Новая генерация", "generate/" + data.topic_id));
        if (!done && !failed && !ctx.signal.aborted) {
            timer = setTimeout(() => poll().catch(error => ctx.message(error.message,
                "error", button("Продолжить проверку", ctx.reload))), 1500);
        }
    };
    let timer;
    ctx.signal.addEventListener("abort", () => clearTimeout(timer), {once: true});
    await poll();
}
