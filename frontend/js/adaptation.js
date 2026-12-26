import {catalog, synthetic} from "./topics.js";
import {level, transition} from "./feedback.js";
import {badge, button, dateTime, el, link, muted, pager, row, stack} from "./ui.js";

export async function profile(ctx, id) {
    if (!id) return catalog(ctx, "profile");
    const path = "/api/adaptation/" + id;
    const [topic, data] = await Promise.all([ctx.call("/api/topics/" + id), ctx.call(path)]);
    const reset = button("Сбросить профиль", () => {
        if (!confirm("Вернуть средний уровень и обнулить счётчики по этой теме? История прохождений и старые результаты сохранятся.")) return;
        ctx.run(async () => {
            await ctx.call(path + "/reset", "POST", {});
            ctx.reload();
        });
    }, "quiet");
    const streak = data.correct_streak ? data.correct_streak + " верно" :
        data.incorrect_streak ? data.incorrect_streak + " неверно" : "Нет";
    const stats = [["Ответов", data.total_answers], ["Верных", data.correct_answers],
        ["Точность", data.accuracy + "%"], ["Серия", streak]];
    const events = el("section", "panel events");
    async function load(offset) {
        const page = await ctx.call(path + "/events?limit=8&offset=" + offset);
        events.replaceChildren(el("h2", "", "История уровня"),
            ...page.items.map(event => el("div", "spread event",
                transition(event), muted(dateTime(event.created_at)))),
            pager(ctx, page, load));
        if (!page.items.length) events.append(muted("Ответьте на вопрос в обычной игре, чтобы увидеть первое событие."));
    }
    await load(0);
    ctx.show(row(link("‹ Сложность по темам", "profile"), badge(synthetic(topic) ? "Демо" : "Wikimedia")),
        el("h1", "", topic.title),
        el("div", "panel", el("div", "spread",
            stack(muted("Текущий уровень профиля"), el("h2", "total", level(data.difficulty_level))), reset),
            el("div", "stats", stats.map(([label, value]) => stack(muted(label), el("strong", "", value)))),
            muted("Два верных ответа подряд повышают уровень, две ошибки понижают. Сложность вопроса зависит от доступных заданий."),
            row(link("К викторинам", "topic/" + id), link("История прохождений", "history"))),
        events);
}
