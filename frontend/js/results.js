import {badge, button, dateTime, el, field, link, muted, pager, row, select, stack} from "./ui.js";
import {feedback, level, mechanic, picture, transition} from "./feedback.js";
import {startButton} from "./player.js";

export async function result(ctx, id) {
    const data = await ctx.call("/api/attempts/" + id + "/result");
    const demo = sessionStorage.getItem("qf." + ctx.user.user_id + ".demo." + id) === "1";
    const report = el("section", "panel result",
        row(badge(data.preview ? "Предпросмотр" : "Результат"), demo && badge("Демо")),
        el("h1", "", data.quiz_title),
        row(el("strong", "total", data.score + " из " + data.max_score),
            badge(data.accuracy + "% верно"), muted("Ошибок — " + data.incorrect_answers)),
        el("div", "pair", data.mechanics.map(stat => stack(el("h3", "", mechanic(stat.mechanic)),
            muted("Верно " + stat.correct + " из " + stat.total + " • " + stat.accuracy + "%")))),
        row(startButton(ctx, data.quiz_id, data.preview, demo),
            data.preview && ctx.admin && link("К редактору", "edit/" + data.quiz_id),
            link("Каталог", "topics"), link("История", "history"),
            !data.preview && link("Сложность", "profile/" + data.topic_id)));
    const answers = data.questions.map(q => {
        const option = key => q.options.find(item => item.id === key)?.text;
        return el("details", "panel", el("summary", "",
            q.position + ". " + q.text + (q.is_correct ? " • Верно" : " • Ошибка")),
            stack(row(badge(level(q.difficulty)), muted(mechanic(q.mechanic))),
                picture(q, id), el("p", "", "Ваш ответ — " + option(q.selected_option_id)),
                !q.is_correct && el("p", "", "Правильный ответ — " + option(q.correct_option_id)),
                feedback(q)));
    });
    const events = data.questions.filter(q => q.adaptation);
    const timeline = events.length && el("details", "panel", el("summary", "", "Изменения уровня профиля"),
        stack(...events.map(q => row(el("strong", "", "Вопрос " + q.position), transition(q.adaptation)))));
    ctx.show(report, timeline, el("h2", "", "Разбор ответов"), ...answers);
}


export async function historyPage(ctx) {
    const state = select([["", "Все попытки"], ["active", "В процессе"], ["completed", "Завершены"]]);
    const area = stack();
    const filters = row(field("Состояние", state));
    let topic, quiz;
    const topics = new Map();
    const reload = () => ctx.run(() => load(0));
    state.onchange = reload;
    async function load(offset) {
        const query = new URLSearchParams({limit: 8, offset});
        if (state.value) query.set("status", state.value);
        if (topic) query.set("topic_id", topic.id);
        if (quiz) query.set("quiz_id", quiz.id);
        const page = await ctx.call("/api/attempts?" + query);
        const ids = new Set(page.items.map(item => item.topic_id));
        await Promise.all([...ids].filter(id => !topics.has(id)).map(async id =>
            topics.set(id, await ctx.call("/api/topics/" + id))));
        filters.replaceChildren(field("Состояние", state));
        if (topic || quiz) filters.append(button("Снять фильтр • " + (quiz || topic).title, () => {
            topic = quiz = null;
            reload();
        }, "quiet"));
        const cards = page.items.map(item => {
            const finished = item.status === "completed";
            const subject = topics.get(item.topic_id);
            if (subject.external_id.startsWith("synthetic:")) {
                sessionStorage.setItem("qf." + ctx.user.user_id + ".demo." + item.attempt_id, "1");
            }
            return el("article", "panel history",
                row(badge(finished ? "Завершена" : "В процессе", finished ? "success" : ""),
                    muted(dateTime(item.started_at)), muted(subject.title),
                    subject.external_id.startsWith("synthetic:") && badge("Демо")),
                el("div", "spread", el("h2", "", item.quiz_title),
                    el("strong", "", item.score + " из " + item.max_score)),
                row(link(finished ? "Результат" : "Продолжить",
                    (finished ? "result/" : "play/") + item.attempt_id, "primary"),
                    button("По этой теме", () => {
                        topic = subject;
                        quiz = null;
                        reload();
                    }, "quiet"),
                    button("По этой викторине", () => {
                        quiz = {id: item.quiz_id, title: item.quiz_title};
                        topic = null;
                        reload();
                    }, "quiet"),
                    link("Сложность", "profile/" + subject.id)));
        });
        area.replaceChildren(...cards, pager(ctx, page, load));
        if (!cards.length) area.prepend(el("div", "panel", muted("Прохождений пока нет."),
            link("К викторинам", "quizzes")));
    }
    ctx.show(el("h1", "", "История прохождений"), filters, area);
    await load(0);
}
