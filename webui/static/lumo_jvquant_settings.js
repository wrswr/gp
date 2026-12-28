/* Supplier token stays server-side; local app settings use the single-user API. */
(() => {
  "use strict";
  const sessionKey = "lumo.jvquant.app-session";
  let stored = { enabled: false };
  try {
    const previous = JSON.parse(sessionStorage.getItem(sessionKey) || "null");
    stored.enabled = previous?.enabled === true;
    // Remove legacy bearer credentials from browser storage immediately.
    sessionStorage.setItem(sessionKey, JSON.stringify(stored));
  } catch (_) {}
  const originalFetch = window.fetch.bind(window);
  // Only the three individual GET endpoints can opt into paid fallback.
  // Batch endpoints and all POST requests remain untouched.
  window.fetch = (input, options = {}) => {
    try {
      const url = new URL(typeof input === "string" ? input : input.url, window.location.href);
      if (stored?.enabled === true && url.origin === window.location.origin &&
          (!options.method || options.method.toUpperCase() === "GET") && typeof input === "string" &&
          /^\/api\/(stock-kline|stock-analysis-suite|intraday-review)\/\d{6}$/.test(url.pathname)) {
        url.searchParams.set("jvquant_fallback", "1");
        return originalFetch(url.toString(), { ...options, credentials: "same-origin" }).then(response => {
          if (response.status !== 401) return response;
          stored = { enabled: false };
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
  const save = form.querySelector("button[type=submit]");
  let busy = false;
  function paint(cfg) {
    stored = { enabled: cfg.single_stock_enabled === true };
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
    if (!response.ok || data.success !== true) throw new Error("操作未完成，请检查本机配置或数据目录。");
    return data;
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy) return;
    busy = true; save.disabled = true;
    try {
      const data = await request("/api/settings/jvquant", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ account_name: form.elements.account_name.value,
          token: form.elements.token.value, clear_token: form.elements.clear_token.checked,
          single_stock_enabled: form.elements.single_stock_enabled.checked,
          daily_symbol_limit: Number(form.elements.daily_symbol_limit.value),
          daily_query_limit: Number(form.elements.daily_query_limit.value) }),
      });
      paint(data.settings);
    } catch (_) { status.textContent = "保存失败，原有配置未被本次无效输入覆盖。请检查输入和本机数据目录。"; }
    finally { busy = false; save.disabled = false; }
  });

  (async () => {
    try {
      const settings = await request("/api/settings/jvquant");
      paint(settings.settings);
      save.disabled = false;
    } catch (_) {
      stored = { enabled: false };
      try { sessionStorage.removeItem(sessionKey); } catch (_) {}
      status.textContent = "本机配置读取失败；未修改已保存内容。可检查本地数据目录后重试。";
    }
  })();
})();
