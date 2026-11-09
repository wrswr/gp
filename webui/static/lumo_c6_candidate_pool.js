/* Request server-side persistence of the full matched pool, not just the UI page. */
(() => {
  "use strict";

  if (document.body?.dataset?.page !== "screener") return;

  const status = document.getElementById("scrSaveC6SnapshotStatus");
  if (!status || typeof window.fetchJson !== "function") return;
  const usernameInput = document.getElementById("c6AuthUsername");
  const passwordInput = document.getElementById("c6AuthPassword");
  const loginButton = document.getElementById("c6AuthLogin");
  const logoutButton = document.getElementById("c6AuthLogout");
  const archivesButton = document.getElementById("c6SnapshotArchives");
  const archiveList = document.getElementById("c6SnapshotArchiveList");
  const authStatus = document.getElementById("c6AuthStatus");
  let sessionToken = null;
  let sessionGeneration = 0;

  function setAuthStatus(message) {
    if (authStatus) authStatus.textContent = message;
  }

  if (loginButton && usernameInput && passwordInput) {
    loginButton.addEventListener("click", async () => {
      loginButton.disabled = true;
      setAuthStatus("正在验证账户…");
      try {
        const response = await fetch("/api/c6/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username: usernameInput.value, password: passwordInput.value }),
          cache: "no-store",
        });
        const payload = await response.json();
        if (!response.ok || payload?.success !== true || typeof payload.access_token !== "string") {
          throw new Error(payload?.error || "登录失败");
        }
        sessionToken = payload.access_token;
        sessionGeneration += 1;
        passwordInput.value = "";
        loginButton.hidden = true;
        logoutButton.hidden = false;
        if (archivesButton) archivesButton.hidden = false;
        setAuthStatus(`已登录：${payload.user?.username || "用户"}（令牌仅保存在当前页面内存）`);
      } catch (error) {
        sessionToken = null;
        setAuthStatus(`登录失败：${error?.message || "请求异常"}`);
      } finally {
        loginButton.disabled = false;
      }
    });
  }

  if (logoutButton) {
    logoutButton.addEventListener("click", async () => {
      const token = sessionToken;
      sessionGeneration += 1;
      sessionToken = null;
      let serverRevocationConfirmed = !token;
      let revocationFailure = "";
      try {
        if (token) {
          const response = await fetch("/api/c6/auth/logout", {
            method: "POST", headers: { Authorization: `Bearer ${token}` }, cache: "no-store",
          });
          serverRevocationConfirmed = Boolean(response?.ok);
          if (!serverRevocationConfirmed) revocationFailure = `HTTP ${response?.status || "错误"}`;
        }
      } catch (error) {
        revocationFailure = error?.message || "网络请求异常";
      } finally {
        logoutButton.hidden = true;
        loginButton.hidden = false;
        if (archivesButton) archivesButton.hidden = true;
        if (archiveList) archiveList.replaceChildren();
        setAuthStatus(serverRevocationConfirmed
          ? "已退出；归档需重新登录"
          : `本页令牌已清除，但服务端撤销未确认（${revocationFailure}）；该会话可能仍有效，请重试退出。`);
        setStatus("已退出；未完成的旧查询结果将被忽略。");
      }
    });
  }

  if (archivesButton && archiveList) {
    archivesButton.addEventListener("click", async () => {
      const token = sessionToken;
      if (!token) {
        archiveList.replaceChildren();
        setAuthStatus("查看历史归档前请先登录");
        return;
      }
      archivesButton.disabled = true;
      archiveList.replaceChildren();
      setAuthStatus("正在读取当前账户的候选归档…");
      try {
        const response = await fetch("/api/c6/candidate-snapshots?limit=20", {
          method: "GET", headers: { Authorization: `Bearer ${token}` }, cache: "no-store",
        });
        const payload = await response.json();
        if (sessionToken !== token) return;
        if (!response.ok || payload?.success !== true || !Array.isArray(payload.items)) {
          throw new Error(payload?.error || `HTTP ${response.status}`);
        }
        const list = document.createElement("ul");
        for (const item of payload.items) {
          const denominator = item?.denominator || {};
          const entry = document.createElement("li");
          entry.textContent = `${item?.saved_at_utc || "时间未知"} · ${item?.source || "来源未知"} · 基座 ${denominator.requested ?? "?"} / 命中 ${denominator.included ?? "?"} / 排除 ${denominator.excluded ?? "?"} / 未评估 ${denominator.not_evaluated ?? "?"} · ${item?.query_id || "ID 未知"} · ${item?.provenance_status || "来源状态未知"}`;
          if (typeof item?.query_id === "string" && item.query_id) {
            const detailButton = document.createElement("button");
            detailButton.type = "button";
            detailButton.textContent = "查看快照详情";
            const detail = document.createElement("pre");
            detail.hidden = true;
            detail.style.maxHeight = "24rem";
            detail.style.overflow = "auto";
            detailButton.onclick = async () => {
              if (sessionToken !== token) return;
              if (!detail.hidden) {
                detail.hidden = true;
                detail.textContent = "";
                return;
              }
              detailButton.disabled = true;
              detail.hidden = false;
              detail.textContent = "正在读取快照…";
              try {
                const response = await fetch(
                  "/api/c6/candidate-snapshots/" + encodeURIComponent(item.query_id),
                  { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" },
                );
                const payload = await response.json();
                if (sessionToken !== token) return;
                if (!response.ok || payload?.success !== true || !payload.snapshot) {
                  throw new Error(payload?.error || `HTTP ${response.status}`);
                }
                detail.textContent = JSON.stringify(payload.snapshot, null, 2);
              } catch (error) {
                if (sessionToken === token) detail.textContent = `读取快照失败：${error?.message || "请求异常"}`;
              } finally {
                detailButton.disabled = false;
              }
            };
            entry.appendChild(detailButton);
            entry.appendChild(detail);
          }
          list.appendChild(entry);
        }
        if (payload.items.length) archiveList.appendChild(list);
        else archiveList.textContent = "当前账户还没有候选归档。";
        setAuthStatus(`已读取 ${payload.returned} 条当前账户归档；来源真实性仍需单独核验`);
      } catch (error) {
        if (sessionToken === token) setAuthStatus(`读取归档失败：${error?.message || "请求异常"}`);
      } finally {
        archivesButton.disabled = false;
      }
    });
  }

  function setStatus(message) {
    status.textContent = message;
  }

  function pathnameOf(url) {
    try {
      return new URL(String(url), window.location.href).pathname;
    } catch (_error) {
      return "";
    }
  }

  const originalFetchJson = window.fetchJson;
  window.fetchJson = async function c6PersistFullScreenerResult(url, options, ...rest) {
    const isScreenerQuery = pathnameOf(url) === "/api/screener/run"
      && String(options?.method || "GET").toUpperCase() === "POST";
    if (!isScreenerQuery) return originalFetchJson.call(this, url, options, ...rest);

    // Candidate queries in the product UI are "query then save". Do not run
    // a query that the current user cannot archive and later review.
    if (!sessionToken) {
      setStatus("开始选股前请先登录；未登录不会运行或保存本次查询。");
      return { ok: false, error: "authorization_required" };
    }
    const queryToken = sessionToken;
    const queryGeneration = sessionGeneration;

    let filters;
    try {
      filters = JSON.parse(options?.body || "{}");
    } catch (_error) {
      setStatus("筛选请求无法归档；请重新运行查询。");
      return { ok: false, error: "candidate_query_request_invalid" };
    }

    filters.persist_candidate_query = true;
    const headers = { ...(options?.headers || {}) };
    headers.Authorization = `Bearer ${queryToken}`;
    const persistedOptions = { ...options, headers, body: JSON.stringify(filters) };
    setStatus("查询完成后将自动归档完整候选决策分母…");
    const result = await originalFetchJson.call(this, url, persistedOptions, ...rest);
    if (sessionToken !== queryToken || sessionGeneration !== queryGeneration) {
      setStatus("登录状态已变化，已忽略旧账户查询结果。");
      return { ok: false, error: "authorization_context_changed" };
    }
    const archive = result?.candidate_snapshot;
    if (result?.ok !== true) {
      setStatus("查询失败，未生成候选快照。");
    } else if (archive?.status === "saved") {
      setStatus(`已归档 ${archive.denominator?.requested ?? "未知"} 只基座成员（命中 ${archive.denominator?.included ?? "未知"}）· ${archive.query_id} · 来源未核验`);
    } else if (archive?.status === "failed") {
      setStatus(`查询已完成，但快照归档失败（${archive.error || "unknown"}）；未标记为已保存。`);
    } else {
      setStatus("查询完成，但服务未返回归档确认；请勿视为已保存。");
    }
    return result;
  };
})();
