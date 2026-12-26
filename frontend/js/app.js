import {brand, button, el, link, muted, row, view} from "./ui.js";
import {login, invite} from "./auth.js";
import {catalog, topic} from "./topics.js";
import {generate, job} from "./generation.js";
import {editor} from "./editor.js";
import {play} from "./player.js";
import {profile} from "./adaptation.js";
import {historyPage, result} from "./results.js";

const pages = {
    play, result, profile, history: historyPage,
    edit: editor,
    generate, job,
    topics: ctx => catalog(ctx),
    quizzes: ctx => catalog(ctx, "quizzes"),
    topic,
    materials: (ctx, id) => topic(ctx, id, true),
    invite,
};
const restricted = new Set(["invite", "generate", "job", "edit", "materials", "preview"]);
const channel = new BroadcastChannel("quizfactory-session");
const header = document.querySelector("header");
let current, user, previous = "";

function leave() {
    return !current?.dirty || confirm("Есть несохранённые изменения. Уйти без сохранения?");
}

function clearState(exceptUser) {
    for (const key of Object.keys(sessionStorage)) {
        if (key.startsWith("qf.") && !key.startsWith("qf." + exceptUser + ".")) {
            sessionStorage.removeItem(key);
        }
    }
}

function signOut(message = "", tone = "error", clear = true) {
    current?.close();
    header.replaceChildren();
    document.body.className = "guest";
    user = null;
    if (clear) {
        clearState();
        history.replaceState(null, "", location.pathname);
    }
    current = view(null, route);
    login(current, async () => {
        channel.postMessage("changed");
        await restore();
    });
    current.message(message, tone);
}

function navigation(page) {
    const items = [["topics", "Темы"], ["quizzes", "Викторины"], ["history", "История"],
        ["profile", "Сложность"]];
    if (user.role === "admin") items.splice(1, 0, ["generate", "Генерация"]);
    const nav = el("nav", "", items.map(([key, title]) => {
        const anchor = link(title, key);
        const section = {topic: "topics", materials: "topics", job: "generate",
            edit: "quizzes", play: "quizzes", result: "history"}[page] || page;
        if (section === key) anchor.setAttribute("aria-current", "page");
        return anchor;
    }));
    const logout = button("Выйти", async () => {
        if (!leave()) return;
        logout.disabled = true;
        const ctx = current;
        try {
            await ctx.call("/auth/logout", "POST");
            channel.postMessage("changed");
            signOut("Вы вышли из аккаунта.", "success");
        } catch (error) {
            ctx.message("Выход не подтверждён. " + error.message);
            logout.disabled = false;
        }
    }, "quiet");
    const account = row(user.role === "admin" && link("+ Игрок", "invite"),
        el("span", "account", user.role === "admin" ? "Редактор" : "Игрок"), logout);
    header.replaceChildren(el("div", "bar", brand(), nav, account));
}

async function route() {
    if (!user) return;
    if (!leave()) {
        history.replaceState(null, "", previous);
        return;
    }
    previous = location.href;
    current?.close();
    const ctx = current = view(user, route);
    document.body.className = "";
    const [page, raw, extra] = (location.hash.slice(1) || "topics").split("/");
    navigation(page);
    const id = Number(raw);
    document.querySelector("main").focus({preventScroll: true});
    window.scrollTo(0, 0);
    if ((raw !== undefined && ["topics", "invite", "history", "quizzes"].includes(page)) ||
        (["topic", "materials", "edit", "job", "play", "result"].includes(page) && !raw) ||
        !Object.hasOwn(pages, page) || extra !== undefined ||
        (raw !== undefined && (!/^[1-9]\d*$/.test(raw) || id > 2147483647)) ||
        (!ctx.admin && restricted.has(page))) {
        ctx.show(el("h1", "", "Страница недоступна"), link("К темам", "topics"));
        return;
    }
    try {
        await pages[page](ctx, id || null);
    } catch (error) {
        ctx.show(el("h1", "", "Не удалось открыть страницу"), muted(error.message),
            row(button("Повторить", route), link("К темам", "topics")));
    }
}

async function restore() {
    current?.close();
    const ctx = current = view(null, route);
    try {
        user = await ctx.call("/auth/me");
        clearState(user.user_id);
        await route();
    } catch (error) {
        if (!ctx.signal.aborted) signOut(error.status === 401 ? "" : error.message, "error", false);
    }
}

channel.onmessage = () => signOut("Сессия изменилась в другой вкладке. Войдите заново.");
window.addEventListener("sessionexpired", () => {
    if (user) signOut("Сессия истекла. Войдите снова.", "error", false);
});
window.addEventListener("hashchange", route);
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
window.addEventListener("beforeunload", event => {
    if (current?.dirty) {
        event.preventDefault();
        event.returnValue = true;
    }
});
restore();
