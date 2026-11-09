/* Supplier token never leaves this form for browser storage. App session is tab-scoped. */
(() => {
  "use strict";
  const sessionKey = "lumo.jvquant.app-session";
  let stored = null;
  try { stored = JSON.parse(sessionStorage.getItem(sessionKey) || "null"); } catch (_) {}
  const originalFetch = window.fetch.bind(window);
  // Only the three individual GET endpoints can opt into paid fallback.
  // Batch endpoints and all POST requests remain untouched.
  window.fetch = (input, options = {}) => {
    try {
      const url = new URL(typeof input === "string" ? input : input.url, window.location.href);
      if (stored?.token && stored.enabled === true && url.origin === window.location.origin &&
          (!options.method || options.method.toUpperCase() === "GET") && typeof input === "string" &&
          /^\/api\/(stock-kline|stock-analysis-suite|intraday-review)\/\d{6}$/.test(url.pathname)) {
        url.searchParams.set("jvquant_fallback", "1");
        const headers = new Headers(options.headers || {});
        headers.set("Authorization", `Bearer ${stored.token}`);
        return originalFetch(url.toString(), { ...options, headers }).then(response => {
          if (response.status !== 401) return response;
          stored = null;
          try { sessionStorage.removeItem(sessionKey); } catch (_) {}
          // Expired optional fallback login must not disable the existing sources.
          return originalFetch(input, options);
        });
      }
    } catch (_) {}
    return originalFetch(input, options);
  };
  const form = document.getElementById("jvquantSettingsForm");
  if (!form) return;
  const status = document.getElementById("jvquantStatus");
  const login = document.getElementById("jvquantLogin");
  const logout = document.getElementById("jvquantLogout");
  const save = form.querySelector("button[type=submit]");
  let session = stored?.token || null;
  let busy = false;
  function paint(cfg) {
    stored = { token: session, enabled: cfg.single_stock_enabled === true };
    try { sessionStorage.setItem(sessionKey, JSON.stringify(stored)); } catch (_) {}
    form.elements.account_name.value = cfg.account_name || "";
    form.elements.token.value = "";
    form.elements.clear_token.checked = false;
    form.elements.single_stock_enabled.checked = cfg.single_stock_enabled === true;
    form.elements.daily_symbol_limit.value = cfg.daily_symbol_limit;
    form.elements.daily_query_limit.value = cfg.daily_query_limit;
    status.textContent = `${cfg.token_masked}。已接个股日线缺数兜底，服务端执行限额；尚未实测账户，五分钟完整K线未接通。`;
  }
  async function request(url, options = {}) {
    const response = await originalFetch(url, { ...options, cache: "no-store", credentials: "same-origin" });
    const data = await response.json();
    if (!response.ok || data.success !== true) throw new Error("操作未完成，请检查登录状态和输入格式。");
    return data;
  }
  login.addEventListener("click", async () => {
    if (busy) return;
    busy = true; login.disabled = true;
    try {
      const data = await request("/api/c6/auth/login", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: document.getElementById("jvquantAppUser").value,
          password: document.getElementById("jvquantAppPassword").value }),
      });
      session = data.access_token;
      document.getElementById("jvquantAppPassword").value = "";
      const settings = await request("/api/settings/jvquant", { headers: { Authorization: `Bearer ${session}` } });
      paint(settings.settings);
      save.disabled = false; logout.hidden = false; login.hidden = true;
    } catch (_) {
      session = null; save.disabled = true;
      stored = null;
      try { sessionStorage.removeItem(sessionKey); } catch (_) {}
      status.textContent = "无法读取配置，请用本软件账户重新登录。";
    } finally { busy = false; login.disabled = false; }
  });
  logout.addEventListener("click", async () => {
    if (busy) return;
    const old = session; session = null; save.disabled = true;
    stored = null;
    try { sessionStorage.removeItem(sessionKey); } catch (_) {}
    form.reset(); login.hidden = false; logout.hidden = true;
    status.textContent = "已退出，配置内容已清除显示。";
    try { if (old) await request("/api/c6/auth/logout", { method: "POST", headers: { Authorization: `Bearer ${old}` } }); } catch (_) {}
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!session || busy) return;
    busy = true; save.disabled = true;
    try {
      const data = await request("/api/settings/jvquant", {
        method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${session}` },
        body: JSON.stringify({ account_name: form.elements.account_name.value,
          token: form.elements.token.value, clear_token: form.elements.clear_token.checked,
          single_stock_enabled: form.elements.single_stock_enabled.checked,
          daily_symbol_limit: Number(form.elements.daily_symbol_limit.value),
          daily_query_limit: Number(form.elements.daily_query_limit.value) }),
      });
      paint(data.settings);
    } catch (_) { status.textContent = "保存失败，原有配置未被本次无效输入覆盖。请检查输入或重新登录。"; }
    finally { busy = false; save.disabled = !session; }
  });
})();
