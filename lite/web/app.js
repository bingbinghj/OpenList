"use strict";

/* 登录页公开，文件页和资料页由服务端验证会话后才会输出。
   页面切换使用真实 HTTP 导航，登录、退出、改名或改密码后都会重新检查会话，
   避免仅修改浏览器路由时继续显示已经失效的账号页面。 */
const $ = (id) => document.getElementById(id);
const translations = {
  zh: {
    home: "首页", name: "名称", modified: "修改时间", size: "大小",
    empty: "暂无文件", total: "共 0 项", login: "登录", loginTo: "登录到",
    username: "用户名", password: "密码", usernamePlaceholder: "输入您的用户名",
    passwordPlaceholder: "输入您的密码", remember: "记住账号", forgot: "忘记密码？",
    clear: "清除", theme: "切换主题", language: "切换语言", profile: "个人资料",
    logout: "退出登录", changePassword: "修改密码", currentPassword: "当前密码",
    newPassword: "新密码", confirmPassword: "确认新密码",
    passwordHint: "新密码至少 12 个字符。", save: "保存",
    changeUsername: "修改用户名", newUsername: "新用户名",
    usernameHint: "支持字母、数字、点、下划线和连字符，最多 64 字节。",
    contact: "请联系站点管理员重置密码。", mismatch: "两次输入的新密码不一致。",
    changed: "密码已修改，请重新登录。", renamed: "用户名已修改，请使用新用户名重新登录。",
    success: "登录成功", unavailable: "暂时无法连接，请稍后重试。",
    invalid: "用户名或密码错误", wait: "尝试次数过多，请稍后重试。",
    oldWrong: "当前密码错误", signIn: "请先登录",
    length: "新密码至少 12 个字符，最多 128 字节。",
    usernameInvalid: "用户名不能为空，仅支持字母、数字、点、下划线和连字符，最多 64 字节。",
    usernameTaken: "该用户名已被其他账号使用。", noChanges: "请填写需要修改的新用户名或密码。",
    saveFailed: "无法保存账号，请稍后重试。"
  },
  en: {
    home: "Home", name: "Name", modified: "Modified", size: "Size",
    empty: "No files", total: "0 items", login: "Login", loginTo: "Login to the",
    username: "Username", password: "Password", usernamePlaceholder: "Input your username",
    passwordPlaceholder: "Input your password", remember: "Remember username", forgot: "Forget password?",
    clear: "Clear", theme: "Toggle theme", language: "Switch language", profile: "Profile",
    logout: "Log out", changePassword: "Change password", currentPassword: "Current password",
    newPassword: "New password", confirmPassword: "Confirm new password",
    passwordHint: "Use at least 12 characters.", save: "Save",
    changeUsername: "Change username", newUsername: "New username",
    usernameHint: "Use letters, numbers, dot, underscore or hyphen; at most 64 bytes.",
    contact: "Contact the site administrator to reset your password.",
    mismatch: "The new passwords do not match.", changed: "Password changed. Please sign in again.",
    renamed: "Username changed. Please sign in with your new username.",
    success: "Signed in", unavailable: "Unable to connect. Please retry later.",
    invalid: "Invalid username or password", wait: "Too many attempts. Please retry later.",
    oldWrong: "Current password is incorrect", signIn: "Please sign in",
    length: "Use at least 12 characters and at most 128 bytes.",
    usernameInvalid: "Use a nonempty username containing letters, numbers, dot, underscore or hyphen, at most 64 bytes.",
    usernameTaken: "This username is already in use.", noChanges: "Enter a new username or password to change.",
    saveFailed: "Could not save the account. Please retry later."
  }
};
let lang = localStorage.getItem("openlist-language") === "en" ? "en" : "zh";
let me = null;
let settings = {};
let noticeTimer;
const view = document.body.dataset.view;
const privatePage = document.body.dataset.authenticated === "true";

function text(key) {
  return translations[lang][key] || key;
}
function notify(message, error = false) {
  clearTimeout(noticeTimer);
  $("notice").textContent = message;
  $("notice").classList.toggle("error", error);
  $("notice").hidden = false;
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 4500);
}
function translate() {
  document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
  document.querySelectorAll("[data-t]").forEach((el) => { el.textContent = text(el.dataset.t); });
  document.querySelectorAll("[data-placeholder]").forEach((el) => { el.placeholder = text(el.dataset.placeholder); });
  document.querySelectorAll("[data-label]").forEach((el) => { el.setAttribute("aria-label", text(el.dataset.label)); });
  document.querySelectorAll(".language").forEach((el) => { el.textContent = lang === "zh" ? "EN" : "中文"; });
  document.querySelectorAll(".account-link").forEach((el) => {
    el.textContent = text(me ? "profile" : "login");
    el.href = me ? "/@manage/profile" : "/@login";
  });
}
function render() {
  if (privatePage && !me) {
    document.querySelectorAll(".page").forEach((el) => { el.hidden = true; });
    location.replace("/@login");
    return;
  }
  document.querySelectorAll(".page").forEach((el) => { el.hidden = el.id !== view; });
  const title = settings.site_title || "OpenList";
  document.title = (view === "login" ? text("loginTo") + " " : view === "profile" ? text("profile") + " - " : "") + title;
  document.querySelectorAll(".site-title").forEach((el) => { el.textContent = title; });
  if ($("profile-username")) $("profile-username").textContent = me ? me.username : "";
  translate();
}
function errorMessage(message) {
  const known = {
    "Invalid username or password": "invalid",
    "Too many sign-in attempts. Try again later.": "wait",
    "Please retry in a moment": "wait",
    "Current password is incorrect": "oldWrong",
    "Please sign in": "signIn",
    "New password must contain at least 12 characters and at most 128 bytes": "length",
    "Username must contain 1 to 64 bytes using letters, numbers, dot, underscore or hyphen": "usernameInvalid",
    "Username is already in use": "usernameTaken",
    "No account changes requested": "noChanges",
    "Could not save the account": "saveFailed"
  };
  return known[message] ? text(known[message]) : message;
}
async function api(path, body, method) {
  const res = await fetch("/api" + path, {
    method: method || (body === undefined ? "GET" : "POST"),
    credentials: "same-origin",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  const result = await res.json();
  if (!res.ok || result.code !== 200) {
    const error = new Error(errorMessage(result.message || text("unavailable")));
    error.status = res.status;
    throw error;
  }
  return result.data;
}
async function refresh() {
  settings = await api("/public/settings");
  // 登录页不请求任何受保护内容；只有已经通过服务端门禁的页面才验证账号、读取目录。
  if (privatePage) {
    try {
      me = await api("/me");
      if ($("new-username")) $("new-username").value = me.username;
      if (view === "home") await api("/fs/list", { path: "/", page: 1, per_page: 30 });
    } catch (error) {
      if (error.status === 401) {
        me = null;
        render();
        return;
      }
      throw error;
    }
  }
  render();
}
async function hashPassword(value) {
  const bytes = new TextEncoder().encode(value + "-https://github.com/alist-org/alist");
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (x) => x.toString(16).padStart(2, "0")).join("");
}
function showLoginAfterChange(message) {
  // 只传递通知代码，不在浏览器存储中保存密码或会话令牌。
  sessionStorage.setItem("openlist-notice", message);
  location.replace("/@login");
}
function showError(error) {
  if (privatePage && error.status === 401 && error.message === text("signIn")) {
    location.replace("/@login");
    return;
  }
  notify(error.message || text("unavailable"), true);
}

/* 语言和主题图标的位置、大小与官方登录页一致；语言菜单保留中英文两项。 */
function closeLanguageMenus() {
  document.querySelectorAll(".language-menu").forEach((menu) => { menu.hidden = true; });
  document.querySelectorAll(".language-toggle").forEach((button) => { button.setAttribute("aria-expanded", "false"); });
}
function setLanguage(value) {
  lang = value === "en" ? "en" : "zh";
  localStorage.setItem("openlist-language", lang);
  closeLanguageMenus();
  render();
}
document.querySelectorAll(".language").forEach((button) => {
  button.addEventListener("click", () => setLanguage(lang === "zh" ? "en" : "zh"));
});
document.querySelectorAll(".language-toggle").forEach((button) => {
  button.addEventListener("click", () => {
    const menu = button.nextElementSibling;
    const opened = !menu.hidden;
    closeLanguageMenus();
    menu.hidden = opened;
    button.setAttribute("aria-expanded", String(!opened));
    if (!opened) menu.querySelector("button").focus();
  });
});
document.querySelectorAll("[data-language]").forEach((button) => {
  button.addEventListener("click", () => {
    setLanguage(button.dataset.language);
    document.querySelector(".language-toggle").focus();
  });
});
document.addEventListener("click", (event) => {
  if (!event.target.closest(".language-control")) closeLanguageMenus();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeLanguageMenus();
});
const initialTheme = localStorage.getItem("openlist-theme") ||
  (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
document.documentElement.dataset.theme = initialTheme === "dark" ? "dark" : "light";
document.querySelectorAll(".theme").forEach((button) => {
  button.addEventListener("click", () => {
    const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("openlist-theme", theme);
  });
});
$("forgot").addEventListener("click", () => notify(text("contact")));
$("username").value = localStorage.getItem("openlist-username") || "";
$("remember").checked = !!$("username").value;
$("login-form").addEventListener("reset", () => {
  localStorage.removeItem("openlist-username");
  setTimeout(() => { $("username").value = ""; $("password").value = ""; $("remember").checked = false; }, 0);
});
$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = event.currentTarget.querySelector("[type=submit]");
  if (submit.disabled) return;
  submit.disabled = true;
  try {
    const username = $("username").value;
    const password = await hashPassword($("password").value);
    await api("/auth/login/hash", { username, password });
    if ($("remember").checked) localStorage.setItem("openlist-username", username);
    else localStorage.removeItem("openlist-username");
    $("password").value = "";
    sessionStorage.setItem("openlist-notice", "success");
    location.replace("/");
  } catch (error) {
    showError(error);
  } finally {
    submit.disabled = false;
  }
});
$("logout")?.addEventListener("click", async () => {
  try {
    await api("/auth/logout", {});
    location.replace("/@login");
  } catch (error) {
    showError(error);
  }
});

/* 改名和改密码都需要当前密码；服务器保存成功后撤销所有旧会话，浏览器重新进入登录页。 */
$("username-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = event.currentTarget.querySelector("[type=submit]");
  if (submit.disabled) return;
  const username = $("new-username").value;
  if (!/^[\p{L}\p{N}._-]+$/u.test(username) || new TextEncoder().encode(username).length > 64) {
    notify(text("usernameInvalid"), true);
    return;
  }
  if (username === me.username) {
    notify(text("noChanges"), true);
    return;
  }
  submit.disabled = true;
  try {
    await api("/me", { username, current_password: $("username-current-password").value });
    if (localStorage.getItem("openlist-username") === me.username) localStorage.setItem("openlist-username", username);
    $("username-current-password").value = "";
    showLoginAfterChange("renamed");
  } catch (error) {
    showError(error);
  } finally {
    submit.disabled = false;
  }
});
$("password-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  if ($("new-password").value !== $("confirm-password").value) {
    notify(text("mismatch"), true);
    return;
  }
  const submit = form.querySelector("[type=submit]");
  if (submit.disabled) return;
  submit.disabled = true;
  try {
    await api("/me", { current_password: $("current-password").value, password: $("new-password").value });
    form.reset();
    showLoginAfterChange("changed");
  } catch (error) {
    showError(error);
  } finally {
    submit.disabled = false;
  }
});
window.addEventListener("pageshow", (event) => {
  // 处理浏览器前进/后退缓存：重新确认受保护页面的会话，不恢复已经退出的账号内容。
  if (event.persisted && privatePage) {
    document.querySelectorAll(".page").forEach((el) => { el.hidden = true; });
    refresh().catch(showError);
  }
});
// 受保护页先等待账号验证，防止慢链路下表单早于 me 初始化即可提交；语言切换不重置正在编辑的用户名。
if (privatePage) document.querySelectorAll(".page").forEach((el) => { el.hidden = true; });
translate();
refresh().then(() => {
  const pending = sessionStorage.getItem("openlist-notice");
  if (pending && translations[lang][pending]) {
    sessionStorage.removeItem("openlist-notice");
    notify(text(pending));
  }
}).catch((error) => {
  if (privatePage) {
    document.querySelectorAll(".page").forEach((el) => { el.hidden = true; });
  }
  showError(error);
});
