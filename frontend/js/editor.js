import {badge, button, el, field, input, link, muted, row, select, stack} from "./ui.js";
import {media, sourceCard, synthetic} from "./topics.js";
import {startButton} from "./player.js";

const area = (value, required = true) => Object.assign(el("textarea"), {
    rows: 2, value, required, maxLength: 15000,
});

function evidenceEditor(links, sources, changed) {
    const entries = new Map();
    const list = stack();
    const summary = el("summary");
    const update = () => { summary.textContent = "Доказательства (" + entries.size + ")"; };
    function add(item) {
        const choice = select(sources.map(s => [s.id, s.title + " • " +
            (s.content || s.url).slice(0, 75)]), item?.source_id);
        const quote = area(item?.evidence || "");
        const details = el("details", "", el("summary", "", "Изучить источник"));
        const inspect = () => {
            const source = sources.find(s => s.id === Number(choice.value));
            details.replaceChildren(el("summary", "", "Изучить источник"), sourceCard(source));
        };
        inspect();
        choice.onchange = inspect;
        const entry = el("div", "stack evidence", field("Источник", choice),
            details, field("Цитата", quote), row(button("Удалить привязку", () => {
                entries.delete(entry);
                entry.remove();
                update();
                changed();
            }, "quiet")));
        list.append(entry);
        entries.set(entry, () => ({source_id: Number(choice.value), evidence: quote.value}));
        update();
    }
    links.forEach(add);
    update();
    return {
        node: el("details", "", summary, list, button("Добавить доказательство", () => {
            add();
            changed();
            list.lastChild.querySelector("select").focus();
        }, "quiet")),
        read: () => Array.from(entries.values(), read => read()),
    };
}

function questionFields(q, sources, changed) {
    const text = area(q.text);
    const explanation = area(q.explanation);
    const difficulty = select([[1, "Лёгкий"], [2, "Средний"], [3, "Сложный"]], q.difficulty);
    const type = select([["multiple_choice", "Выбор ответа"], ["image_guess", "По изображению"]], q.type);
    const images = sources.filter(s => s.type === "image");
    const image = select([["", "Выберите изображение"], ...images.map(s => [s.id, s.title])], q.image_source_id);
    const preview = stack();
    const picker = stack(field("Изображение", image), preview,
        muted("Добавьте изображение в доказательства. Для игры подходят только CC0 и общественное достояние."));
    function displayImage() {
        picker.hidden = type.value !== "image_guess";
        image.required = !picker.hidden;
        const selected = images.find(s => s.id === Number(image.value));
        const picture = media(selected?.source_metadata.url, "Иллюстрация");
        preview.replaceChildren(...(picture ? [picture] : []));
    }
    type.onchange = image.onchange = displayImage;
    displayImage();

    const choices = q.options.map(o => {
        const radio = input({type: "radio", name: "correct", checked: o.is_correct});
        radio.setAttribute("aria-label", "Правильный ответ " + o.position);
        const value = area(o.text);
        value.rows = 1;
        value.setAttribute("aria-label", "Вариант " + o.position);
        return {node: row(radio, value),
            read: () => ({position: o.position, text: value.value, is_correct: radio.checked})};
    });
    const evidence = evidenceEditor(q.sources, sources, changed);
    return {
        node: stack(field("Вопрос", text),
            el("div", "pair", field("Механика", type), field("Уровень", difficulty)), picker,
            el("div", "answers", muted("Отметьте правильный вариант"), ...choices.map(c => c.node)),
            field("Объяснение", explanation), evidence.node),
        read: () => ({
            text: text.value, explanation: explanation.value, difficulty: Number(difficulty.value),
            type: type.value, image_source_id: picker.hidden ? null : Number(image.value),
            options: choices.map(c => c.read()), sources: evidence.read(),
        }),
    };
}

function metadata(quiz) {
    const title = input({value: quiz.title, maxLength: 255});
    const description = area(quiz.description, false);
    return {
        node: stack(field("Название", title), field("Описание", description)),
        read: () => ({title: title.value, description: description.value}),
    };
}

export async function editor(ctx, id) {
    const path = "/api/quizzes/" + id;
    let quiz = await ctx.call(path);
    const sources = (await ctx.call("/api/topics/" + quiz.topic_id + "/sources"))
        .filter(source => source.status === "ready");
    const demo = synthetic(await ctx.call("/api/topics/" + quiz.topic_id));
    let index = 0;
    function draw() {
        const count = quiz.questions.filter(q => q.is_reviewed).length;
        const q = quiz.questions[index];
        const published = quiz.status === "ready";
        const save = button("Сохранить");
        save.disabled = true;
        const mark = button("Подтвердить проверку", () => commit("review"));
        const publish = button("Опубликовать", () => commit("ready"));
        publish.disabled = count !== 5 || published;
        const changed = () => {
            ctx.dirty = true;
            save.disabled = false;
            mark.disabled = publish.disabled = true;
        };
        const fields = q ? questionFields(q, sources, changed) : metadata(quiz);
        const form = el("form", "panel editor-form",
            el("div", "spread", el("h2", "", q ? "Вопрос " + q.position : "О викторине"),
                q && (q.is_reviewed ? badge("Проверен", "success") : badge("Нужна проверка"))),
            fields.node, row(save, q && !q.is_reviewed && mark));
        form.oninput = changed;
        form.onsubmit = event => {
            event.preventDefault();
            if (ctx.dirty) commit("save");
        };
        form.addEventListener("invalid", event => {
            const details = event.target.closest("details");
            if (details) details.open = true;
        }, true);
        function tab(label, position) {
            const control = button(label, () => {
                if (ctx.dirty && !confirm("Перейти без сохранения изменений?")) return;
                ctx.dirty = false;
                ctx.message("");
                index = position;
                draw();
            }, index === position ? "primary" : "quiet");
            control.setAttribute("aria-pressed", String(index === position));
            return control;
        }
        const tabs = el("div", "question-tabs", tab("Описание", -1),
            quiz.questions.map((item, i) => tab(item.position + (item.is_reviewed ? " ✓" : ""), i)));
        const aside = el("aside", "stack", el("h3", "", "Проверено " + count + " из 5"), tabs,
            muted("Изменение вопроса снимет его проверку и вернёт викторину в черновики."),
            startButton(ctx, id, true, demo), published ? startButton(ctx, id, false, demo) : publish);
        ctx.show(row(link("‹ Викторины темы", "topic/" + quiz.topic_id),
            badge(published ? "Опубликована" : "Черновик", published ? "success" : ""),
            badge(demo ? "Демо" : "Wikimedia")), el("h1", "", quiz.title), el("div", "editor", aside, form));
        function commit(action) {
            ctx.run(async () => {
                const question = q && action !== "ready";
                const target = question ? "/api/questions/" + q.id : path;
                const payload = {expected_revision: question ? q.revision : quiz.revision};
                if (action === "save") Object.assign(payload, fields.read());
                const result = action === "save" ? await ctx.call(target, "PATCH", payload)
                    : await ctx.call(target + "/" + action, "POST", payload);
                quiz = question ? await ctx.call(path) : result;
                ctx.dirty = false;
                if (action === "review") {
                    const next = quiz.questions.findIndex(item => !item.is_reviewed);
                    if (next !== -1) index = next;
                }
                draw();
                ctx.message({save: "Изменения сохранены.", review: "Вопрос проверен.",
                    ready: "Викторина опубликована."}[action], "success");
            }, error => {
                if (error.status === 409) {
                    ctx.message(error.body?.error === "quiz_not_ready"
                        ? "Проверьте все вопросы перед публикацией."
                        : "Конфликт версий. Ввод сохранён в форме. При загрузке он будет заменён.",
                        "error", button("Загрузить актуальную версию", ctx.reload, "quiet"));
                    return true;
                }
                if (error.status === 422) {
                    ctx.message("Проверьте уникальность вариантов, доказательства и соответствие изображения механике.");
                    return true;
                }
                return false;
            });
        }
    }
    draw();
}
