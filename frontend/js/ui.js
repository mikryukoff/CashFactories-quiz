import {CommonApi} from "./api.js";

// Only static element names and properties. Child strings always become text.
export function el(tag, className, ...children) {
    const node = document.createElement(tag);
    node.className = className || "";
    node.append(...children.flat().filter(child => child != null && child !== false));
    return node;
}
export const row = (...children) => el("div", "row", ...children);
export const stack = (...children) => el("div", "stack", ...children);
export const muted = text => el("p", "muted", text);
export const badge = (text, tone = "") => el("span", "badge " + tone, text);
export const field = (label, control) => el("label", "field", label, control);
export const input = (props = {}) => Object.assign(el("input"), {required: true}, props);
export function select(items, value) {
    const node = el("select");
    for (const [id, label] of items) node.add(new Option(label, id));
    if (value != null) node.value = value;
    return node;
}
export function link(text, route, style = "") {
    return Object.assign(el("a", style, text), {href: "#" + route});
}
export function button(text, action, style = "primary") {
    return Object.assign(el("button", style, text), {
        type: action ? "button" : "submit", onclick: action || null,
    });
}
export function external(url, label) {
    if (!/^https?:\/\//i.test(url) || !URL.canParse(url)) return null;
    return Object.assign(el("a", "", label), {
        href: url, rel: "noopener noreferrer", target: "_blank",
    });
}
export const brand = () => el("div", "brand",
    Object.assign(el("img"), {src: "/favicon.svg", alt: ""}), "QuizFactory");

export function view(user, reload) {
    const screen = document.querySelector("#screen");
    const notice = document.querySelector("#notice");
    const controller = new AbortController();
    const signal = controller.signal;
    const call = (path, method = "GET", data) => CommonApi.api(path, {method, data, signal});
    const show = (...items) => {
        if (signal.aborted) return;
        screen.replaceChildren(...items.filter(Boolean));
        document.title = (screen.querySelector("h1")?.textContent || "Викторины") + " · QuizFactory";
    };
    function message(text, tone = "error", ...actions) {
        if (signal.aborted) return;
        notice.replaceChildren();
        if (text) {
            notice.append(el("div", "notice row " + tone, text, ...actions));
            notice.scrollIntoView({block: "nearest"});
        }
    }
    let busy = false;
    async function run(task, onError) {
        if (busy || signal.aborted) return;
        busy = true;
        message("");
        const controls = screen.querySelectorAll("button:enabled,input:enabled,select:enabled,textarea:enabled");
        controls.forEach(control => { control.disabled = true; });
        screen.setAttribute("aria-busy", "true");
        try {
            await task();
        } catch (error) {
            if (!signal.aborted && !onError?.(error)) message(error.message);
        } finally {
            busy = false;
            controls.forEach(control => { control.disabled = false; });
            if (!signal.aborted) screen.removeAttribute("aria-busy");
        }
    }
    message("");
    screen.removeAttribute("aria-busy");
    const loading = muted("Загрузка…");
    loading.setAttribute("role", "status");
    show(loading);
    return {user, admin: user?.role === "admin", signal, show, call, run, message, reload,
        close: () => controller.abort(), dirty: false};
}


export function dateTime(value) {
    const date = new Date(/[Z+]|-\d\d:\d\d$/.test(value) ? value : value + "Z");
    return date.toLocaleString("ru", {dateStyle: "medium", timeStyle: "short"});
}

export function pager(ctx, data, load) {
    const {total, offset, limit} = data;
    const go = page => ctx.run(() => load(page));
    return row(offset > 0 && button("Назад", () => go(offset - limit), "quiet"),
        muted("Всего — " + total),
        offset + limit < total && button("Далее", () => go(offset + limit), "quiet"));
}
