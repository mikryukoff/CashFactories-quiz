import {badge, el, external, muted, row, stack} from "./ui.js";

export const level = n => ["", "Лёгкий", "Средний", "Сложный"][n];
export const mechanic = key => key === "image_guess" ? "По изображению" : "Выбор ответа";
const reasons = {
    unchanged: "Первый ответ в серии", increase: "Два верных ответа подряд",
    decrease: "Две ошибки подряд", upper_bound: "Уже максимальный уровень",
    lower_bound: "Уже минимальный уровень", reset: "Сброс профиля",
};
export function transition(event) {
    return row(badge(level(event.old_difficulty) + " → " + level(event.new_difficulty)),
        muted(reasons[event.reason] || "Уровень после ответа"));
}

export function picture(item, attempt) {
    if (!item.image_url) return null;
    if (item.image_url !== "/api/attempts/" + attempt + "/questions/" +
        item.attempt_question_id + "/image") return muted("Некорректный адрес изображения.");
    const image = Object.assign(el("img", "question-image"), {
        src: item.image_url, alt: "Изображение к вопросу",
    });
    image.onerror = () => image.replaceWith(muted("Изображение недоступно. Обновите страницу."));
    return image;
}

export function feedback(item) {
    const details = el("details", "", el("summary", "", "Доказательства и источники"),
        stack(...item.sources.map(s => el("div", "proof", el("strong", "", s.title),
            el("p", "", s.evidence),
            muted([s.author, s.license, s.attribution].filter(Boolean).join(" · ")),
            row(s.url.startsWith("synthetic:") ? badge("Демо") : external(s.url, "Источник"),
                external(s.license_url, "Лицензия"))))));
    return stack(el("p", "", item.explanation), details,
        item.adaptation && stack(muted("Уровень профиля после ответа"), transition(item.adaptation)));
}
