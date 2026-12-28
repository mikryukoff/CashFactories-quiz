import {startButton} from "./player.js";
import {badge, button, el, external, link, muted, row, stack} from "./ui.js";

export const synthetic = topic => topic.external_id.startsWith("synthetic:");
const sources = {wikimedia: "Wikimedia", offline: "Архив", synthetic: "Демо"};
export const sourceLabel = t => synthetic(t) ? "Демо" :
    t.external_id.startsWith("offline:") ? "Wikimedia • архив" : "Wikimedia • рейтинг";
const categories = {politics: "Политика", person: "Личности", cinema: "Кино", culture: "Культура",
    science: "Наука", geography: "География", other: "Разное", history: "История"};
const kind = topic => categories[topic.category] || topic.category;
const demoText = "Демо • Темы, персонажи, факты и изображения вымышлены. Материалы доступны без интернета.";

export function media(url, alt) {
    if (!/^\/media\/[a-f0-9]{64}\.(png|jpg|webp)$/.test(url)) return null;
    const image = Object.assign(el("img", "source-image"), {src: url, alt, loading: "lazy"});
    image.onerror = () => image.replaceWith(muted("Изображение недоступно"));
    return image;
}

export function sourceCard(source) {
    const meta = source.source_metadata || {};
    const info = meta.image || meta;
    const image = source.type === "image" && media(source.media_url || meta.url, source.title);
    const text = source.content || meta.value_display;
    return el("article", "panel source", image,
        row(el("h3", "", source.title),
            source.status === "ready" ? badge("Готово", "success") : badge("Ошибка", "error")),
        text && text !== source.title && el("p", "", text),
        row(external(source.url, "Перейти к источнику"),
            source.url?.startsWith("synthetic:") && muted("Демо"),
            muted([source.author, source.license, info.attribution].filter(Boolean).join(" · ")),
            external(info.license_url, "Лицензия")),
        meta.revision != null && muted("Версия " + meta.revision));
}

function card(ctx, topic, page) {
    const main = {topics: ["Открыть тему", "topic"], quizzes: ["Викторины", "topic"],
        generate: ["Выбрать тему", "generate"], profile: ["Мой уровень", "profile"]}[page];
    const art = ["person", "culture", "cinema"].includes(topic.category) ? topic.category : "book";
    return el("article", "topic", el("div", "cover " + art,
        media(topic.image_url, topic.title) || el("span", "symbol")),
        el("div", "body stack",
            row(badge(kind(topic)), muted(sourceLabel(topic))),
            el("h2", "", topic.title), muted(topic.description),
            topic.external_id.startsWith("wiki:") && muted("№ " + topic.popularity_rank + " • " +
                topic.popularity_value.toLocaleString("ru") + " просмотров за " + topic.popularity_date),
            row(link(main[0], main[1] + "/" + topic.id, "primary"),
                ctx.admin && page === "topics" && link("Материалы", "materials/" + topic.id))));
}

export async function catalog(ctx, page = "topics") {
    const key = "qf." + ctx.user.user_id + ".source";
    const stored = sessionStorage.getItem(key);
    const source = Object.hasOwn(sources, stored) ? stored : "wikimedia";
    const demo = source === "synthetic", offline = source === "offline";
    const heading = {topics: "Каталог тем", quizzes: "Викторины", generate: "Генерация",
        profile: "Сложность по темам"}[page];
    function switchMode(mode) {
        sessionStorage.setItem(key, mode);
        ctx.reload();
    }
    const tabs = el("div", "switch", ...Object.keys(sources).map(mode => {
        const tab = button(sources[mode], () => switchMode(mode));
        tab.setAttribute("aria-pressed", String(source === mode));
        return tab;
    }));
    const content = stack();
    const rank = Object.assign(el("input"), {type: "number", min: "1", max: "1000", placeholder: "Позиция в рейтинге"});
    rank.setAttribute("aria-label", "Позиция в рейтинге");
    const action = demo ? "Загрузить демо" : offline ? "Загрузить архив" : "Обновить темы";
    const refresh = button(action, () => ctx.run(async () => {
        refresh.textContent = "Загрузка…";
        try {
            if (source === "wikimedia" && !rank.reportValidity()) return;
            const target = source === "wikimedia" && rank.value ? "&rank=" + rank.value : "";
            await ctx.call("/api/topics/refresh?source=" + source + target, "POST");
            offset = 0;
            await load();
            ctx.message("Материалы обновлены.", "success");
        } finally {
            refresh.textContent = action;
        }
    }, error => {
        if (source !== "wikimedia" || error.status !== 503) return false;
        ctx.message("Wikimedia недоступна. Повторите обновление или откройте демо.",
            "error", button("Открыть демо", () => switchMode("synthetic"), "quiet"));
        return true;
    }));
    ctx.show(el("div", "spread", el("h1", "", heading), tabs),
        el("div", "spread", muted(demo ? demoText : offline ? "Сохранённые материалы Wikimedia о жизни и семье известных людей. Доступны без сети." : "Просмотры русской Википедии за сутки. Укажите позицию или оставьте поле пустым для первых тем."),
            ctx.admin && page === "topics" && row(source === "wikimedia" && rank, refresh)), content);
    let offset = 0;
    async function load() {
        content.replaceChildren(muted("Загружаем темы…"));
        const topics = await ctx.call("/api/topics?source=" + source + "&limit=12&offset=" + offset);
        const hint = page === "topics" && ctx.admin
            ? muted(offline ? "Нажмите «Загрузить архив», чтобы открыть три реальные темы." : demo ? "Нажмите «Загрузить демо», чтобы открыть три локальные темы." :
                "Нажмите «Обновить темы» или выберите «Демо» для работы без интернета.")
            : link("Перейти в каталог", "topics");
        const change = delta => ctx.run(() => { offset += delta; return load(); });
        content.replaceChildren(topics.length
            ? el("div", "grid", topics.map(t => card(ctx, t, page)))
            : el("div", "panel", el("h2", "", "Пока нет тем"), hint),
            row(offset > 0 && button("Назад", () => change(-12), "quiet"),
                topics.length === 12 && button("Далее", () => change(12), "quiet")));
    }
    await load();
}

export async function topic(ctx, id, materials = false) {
    const base = "/api/topics/" + id;
    const [topic, items] = await Promise.all([ctx.call(base),
        ctx.call(base + (materials ? "/sources" : "/quizzes"))]);
    const demo = synthetic(topic);
    const heading = stack(link("‹ Каталог тем", "topics"),
        row(badge(sourceLabel(topic)), muted(kind(topic))),
        el("h1", "", topic.title), muted(topic.description),
        demo ? muted(demoText) : external(topic.source_url, "Статья в Википедии"),
        row(ctx.admin && link(materials ? "Викторины" : "Материалы",
            (materials ? "topic/" : "materials/") + id, "quiet"),
            ctx.admin && link("Генерация", "generate/" + id, "primary"),
            link("Моя сложность", "profile/" + id)));
    if (materials) {
        const content = stack();
        const tabs = row();
        function filter(type) {
            const list = items.filter(item => item.type === type);
            content.replaceChildren(list.length ? el("div", "grid", list.map(sourceCard))
                : muted("Материалов этого типа нет."));
            for (const tab of tabs.children) tab.setAttribute("aria-pressed", String(tab.value === type));
        }
        tabs.classList.add("switch");
        for (const [key, title] of Object.entries({article: "Статьи", fact: "Факты", image: "Изображения"})) {
            const count = items.filter(item => item.type === key).length;
            const tab = button(title + " (" + count + ")", () => filter(key));
            tab.value = key;
            tabs.append(tab);
        }
        filter(items.find(item => item.type === "article")?.type || items[0]?.type);
        const assessment = items.findLast(s => s.source_metadata?.assessment)?.source_metadata;
        const warning = assessment?.assessment.generation_5x5 === "insufficient materials" &&
            el("p", "notice error", "Недостаточно проверенных материалов для 5×5. " +
                (assessment.snapshot_hash ? `Кандидатов после проверки — ${assessment.candidate_count}, нужно 25 разных целей и обе механики.` :
                    "Для углублённого сбора нужна биография с проверенным портретом человека или его близких.") +
                " Обновите источники или выберите другую тему.");
        ctx.show(heading, warning, tabs, content);
    } else {
        ctx.show(heading, el("h2", "", "Викторины"),
            !items.length && muted("Доступных викторин пока нет."),
            ...items.map(quiz => el("article", "panel",
                row(el("h3", "", quiz.title), quiz.status === "ready" ? badge("Опубликована", "success") : badge("Черновик")),
                muted(quiz.description), quizActions(ctx, quiz, demo))));
    }
}

function quizActions(ctx, quiz, demo) {
    return row(quiz.status === "ready" && startButton(ctx, quiz.id, false, demo),
        ctx.admin && link("Редактировать", "edit/" + quiz.id),
        ctx.admin && startButton(ctx, quiz.id, true, demo));
}
