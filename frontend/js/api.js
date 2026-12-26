const messages = {
    400: "Проверьте данные запроса.",
    401: "Сессия истекла. Войдите снова.",
    403: "Нет доступа к этому действию.",
    404: "Запись не найдена или больше недоступна.",
    409: "Данные изменились. Проверьте актуальную версию.",
    422: "Проверьте заполнение полей.",
    429: "Слишком много запросов. Попробуйте позже.",
    503: "Сервис временно недоступен. Попробуйте ещё раз.",
};

let refreshing;
let version = 0;

async function request(path, method, data, signal) {
    let response, raw;
    try {
        response = await fetch(path, {
            method, credentials: "include", cache: "no-store", redirect: "error",
            signal: AbortSignal.any([AbortSignal.timeout(90000), ...(signal ? [signal] : [])]),
            headers: data === undefined ? {} : {"Content-Type": "application/json"},
            body: JSON.stringify(data),
        });
        raw = await response.text();
    } catch {
        signal?.throwIfAborted();
        throw new Error("Нет ответа от сервера. Проверьте соединение и повторите запрос.");
    }
    let body;
    try {
        body = raw ? JSON.parse(raw) : null;
    } catch {
        if (response.ok) throw new Error("Сервер вернул нечитаемый ответ.");
    }
    if (response.ok) return body;
    const status = response.status;
    const detail = body?.message;
    const message = messages[status] || "Ошибка сервера. Повторите запрос позже.";
    throw Object.assign(new Error(detail && /[а-яё]/i.test(detail)
        ? message + " " + detail : message), {status, body});
}

export async function api(path, {method = "GET", data, signal} = {}) {
    const before = version;
    try {
        return await request(path, method, data, signal);
    } catch (error) {
        if (error.status !== 401 || (path.startsWith("/auth/") && path !== "/auth/me")) {
            throw error;
        }
    }
    // Refresh rotates both cookies. Share it even if the initiating view closes.
    try {
        if (before === version) {
            refreshing ??= request("/auth/refresh", "POST")
                .then(() => { version++; })
                .finally(() => { refreshing = null; });
            await refreshing;
        }
        signal?.throwIfAborted();
        if (method === "GET") return await request(path, method, data, signal);
        throw new Error("Сессия обновлена. Повторите действие.");
    } catch (error) {
        if (error.status === 401 && !signal?.aborted) {
            window.dispatchEvent(new Event("sessionexpired"));
        }
        throw error;
    }
}

export const CommonApi = {api};
