import {feedback, level, mechanic, picture} from "./feedback.js";
import {badge, button, el, link, muted, row, stack} from "./ui.js";

export function startButton(ctx, quizId, preview = false, demo = false) {
    const key = "qf." + ctx.user.user_id + ".start." + quizId + "." + preview;
    const title = preview ? "Предпросмотр" : "Пройти";
    const launch = button(sessionStorage.getItem(key) ? "Повторить запуск" : title, () => {
        if (ctx.dirty) {
            ctx.message("Сохраните изменения перед запуском.");
            return;
        }
        ctx.run(async () => {
            const request_id = sessionStorage.getItem(key) || crypto.randomUUID();
            sessionStorage.setItem(key, request_id);
            const attempt = await ctx.call("/api/quizzes/" + quizId + "/attempts",
                "POST", {request_id, preview});
            sessionStorage.removeItem(key);
            if (demo) sessionStorage.setItem("qf." + ctx.user.user_id + ".demo." + attempt.id, "1");
            if (attempt.preview) sessionStorage.setItem("qf." + ctx.user.user_id + ".preview." + attempt.id, quizId);
            location.hash = "play/" + attempt.id;
        }, error => {
            launch.textContent = "Повторить запуск";
            ctx.message(error.message);
            return true;
        });
    }, preview ? "quiet" : "primary");
    return launch;
}


export async function play(ctx, id) {
    const path = "/api/attempts/" + id;
    const prefix = "qf." + ctx.user.user_id;
    const preview = sessionStorage.getItem(prefix + ".preview." + id);
    const key = prefix + ".answer." + id;
    const pending = JSON.parse(sessionStorage.getItem(key));
    const back = preview ? link("‹ Редактор", "edit/" + preview) : link("‹ История", "history");
    const top = row(back, badge(preview ? "Предпросмотр" : "Игра"), sessionStorage.getItem(prefix + ".demo." + id) && badge("Демо"));
    let question, selected, choices, submit;
    const game = el("section", "stack game", top);

    function send(payload) {
        // Persist only the two opaque IDs needed for an identical replay.
        sessionStorage.setItem(key, JSON.stringify(payload));
        const retry = button("Повторить отправку", () => send(payload));
        if (choices) {
            for (const choice of choices.children) choice.disabled = true;
            submit.replaceWith(retry);
            submit = retry;
        }
        ctx.run(async () => {
            const answer = await ctx.call(path + "/answers", "POST", payload);
            const report = el("section", "panel feedback",
                row(el("h2", "", answer.is_correct ? "Верно!" : "Неверно"),
                    badge("Счёт " + answer.score + " из " + answer.max_score)),
                feedback(answer), row(button(answer.status === "completed" ?
                    "Посмотреть результат" : "Следующий вопрос", () => {
                    sessionStorage.removeItem(key);
                    if (answer.status === "completed") location.hash = "result/" + id;
                    else ctx.reload();
                })));
            report.setAttribute("role", "status");
            report.tabIndex = -1;
            if (question) {
                question.options.forEach((option, i) => {
                    const node = choices.children[i];
                    if (option.id === answer.correct_option_id) {
                        node.classList.add("correct");
                        node.append(el("strong", "", "✓ Верно"));
                    } else if (option.id === answer.selected_option_id) {
                        node.classList.add("wrong");
                        node.append(el("strong", "", "Ошибка"));
                    }
                });
                submit.remove();
                game.querySelector(".score").textContent = "Счёт " + answer.score + " из " + answer.max_score;
            } else game.replaceChildren(top);
            game.append(report);
            report.focus({preventScroll: true});
            report.scrollIntoView({block: "nearest"});
        }, error => {
            if (error.status === 409) {
                ctx.message("Ответ не совпадает с принятым. Получите текущее состояние игры.",
                    "error", button("Обновить игру", () => {
                        sessionStorage.removeItem(key);
                        ctx.reload();
                    }));
                return true;
            }
            return false;
        });
    }
    if (pending) {
        game.append(el("div", "panel", el("h1", "", "Восстановление ответа"),
            muted("Запросим результат уже выбранного варианта."),
            button("Восстановить ответ", () => send(pending))));
        ctx.show(game);
        return;
    }
    question = await ctx.call(path + "/next");
    if (question.status === "completed") {
        location.replace("#result/" + id);
        return;
    }
    submit = button("Ответить", () => send({
        attempt_question_id: question.attempt_question_id, selected_option_id: selected,
    }));
    submit.disabled = true;
    choices = el("div", "pair options", question.options.map((option, i) => {
        const choice = button(el("span", "letter", "АБВГ"[i]), () => {
            selected = option.id;
            for (const node of choices.children) node.setAttribute("aria-pressed", String(node === choice));
            submit.disabled = false;
        }, "quiet option");
        choice.append(el("span", "", option.text));
        choice.setAttribute("aria-pressed", "false");
        return choice;
    }));
    const meter = Object.assign(el("progress"), {max: question.total_questions, value: question.position});
    meter.setAttribute("aria-label", "Номер вопроса");
    game.append(el("div", "panel",
        el("div", "spread", el("strong", "", "Вопрос " + question.position + " из " + question.total_questions),
            badge("Счёт " + question.score + " из " + question.max_score, "score")),
        meter, row(badge(level(question.difficulty)), muted(mechanic(question.mechanic))),
        el("h1", "", question.text), picture(question, id), choices, submit));
    ctx.show(game);
}
