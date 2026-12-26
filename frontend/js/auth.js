import {brand, button, el, field, input, muted, stack} from "./ui.js";

export function login(ctx, enter, token = null, name = "") {
    const username = input({autocomplete: "username", value: name, maxLength: 100});
    const password = input({type: "password", minLength: token ? 8 : 1, maxLength: 255,
        autocomplete: token ? "new-password" : "current-password"});
    const repeat = input({type: "password", autocomplete: "new-password"});
    const form = el("form", "stack", brand(),
        el("h1", "", token ? "Новый пароль" : "Вход в аккаунт"),
        token ? muted("Замените временный пароль. Минимум 8 символов, заглавная и строчная буквы, цифра и спецсимвол.")
            : field("Логин", username),
        field(token ? "Новый пароль" : "Пароль", password),
        token && field("Повторите пароль", repeat),
        button(token ? "Сменить пароль" : "Войти"),
        token && button("Назад ко входу", () => login(ctx, enter), "quiet"));
    form.onsubmit = event => {
        event.preventDefault();
        ctx.run(async () => {
            if (token) {
                if (repeat.value !== password.value) throw new Error("Пароли не совпадают.");
                await ctx.call("/auth/change-password", "POST", {
                    change_password_token: token, new_password: password.value,
                });
                login(ctx, enter, null, name);
                ctx.message("Пароль изменён. Войдите с новым паролем.", "success");
            } else {
                await ctx.call("/auth/login", "POST", {
                    username: username.value.trim(), password: password.value,
                });
                await enter();
            }
        }, error => {
            if (error.body?.error === "force_password_change") {
                login(ctx, enter, error.body.change_password_token, username.value.trim());
            } else if (error.status === 401) {
                ctx.message(token ? "Время смены пароля истекло. Войдите заново." : "Проверьте логин и пароль.");
            } else return false;
            return true;
        });
    };
    ctx.show(el("div", "login", el("div", "art",
        el("div", "deck", el("b", "", "?"), el("span", "", "✓")),
        el("h2", "", "Пять вопросов.", el("br"), "Ваша викторина.")), form));
}

export function invite(ctx) {
    const name = input({maxLength: 100, autocomplete: "off"});
    const form = el("form", "panel stack", field("Логин игрока", name), button("Создать игрока"));
    form.onsubmit = event => {
        event.preventDefault();
        ctx.run(async () => {
            const user = await ctx.call("/admin/users", "POST", {username: name.value.trim(), role: "user"});
            form.replaceChildren(el("h2", "", user.username),
                muted("Временный пароль показывается один раз. Передайте его игроку безопасным способом."),
                el("output", "temporary", user.temporary_password),
                button("Скрыть пароль", ctx.reload));
        }, error => {
            if (error.status !== 409) return false;
            ctx.message("Этот логин занят. Выберите другой.");
            return true;
        });
    };
    ctx.show(stack(el("h1", "", "Новый игрок"), muted("При первом входе игрок задаст свой пароль."), form));
}
