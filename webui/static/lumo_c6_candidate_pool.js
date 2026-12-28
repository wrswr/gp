/* Request server-side persistence of the full matched pool, not just the UI page. */
(() => {
  "use strict";

  if (document.body?.dataset?.page !== "screener") return;

  const status = document.getElementById("scrSaveC6SnapshotStatus");
  if (!status || typeof window.fetchJson !== "function") return;
  const archivesButton = document.getElementById("c6SnapshotArchives");
  const archiveList = document.getElementById("c6SnapshotArchiveList");
  const authStatus = document.getElementById("c6AuthStatus");

  function setAuthStatus(message) {
    if (authStatus) authStatus.textContent = message;
  }

  if (archivesButton && archiveList) {
    archivesButton.addEventListener("click", async () => {
      archivesButton.disabled = true;
      archiveList.replaceChildren();
      setAuthStatus("正在读取本机候选归档…");
      try {
        const response = await fetch("/api/c6/candidate-snapshots?limit=20", {
          method: "GET", credentials: "same-origin", cache: "no-store",
        });
        const payload = await response.json();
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
                  { credentials: "same-origin", cache: "no-store" },
                );
                const payload = await response.json();
                if (!response.ok || payload?.success !== true || !payload.snapshot) {
                  throw new Error(payload?.error || `HTTP ${response.status}`);
                }
                detail.textContent = JSON.stringify(payload.snapshot, null, 2);
              } catch (error) {
                detail.textContent = `读取快照失败：${error?.message || "请求异常"}`;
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
        else archiveList.textContent = "本机还没有候选归档。";
        setAuthStatus(`已读取 ${payload.returned} 条本机归档；来源真实性仍需单独核验`);
      } catch (error) {
        setAuthStatus(`读取归档失败：${error?.message || "请求异常"}`);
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

    let filters;
    try {
      filters = JSON.parse(options?.body || "{}");
    } catch (_error) {
      setStatus("筛选请求无法归档；请重新运行查询。");
      return { ok: false, error: "candidate_query_request_invalid" };
    }

    filters.persist_candidate_query = true;
    const persistedOptions = {
      ...options, credentials: "same-origin", body: JSON.stringify(filters),
    };
    setStatus("查询完成后将自动归档完整候选决策分母…");
    const result = await originalFetchJson.call(this, url, persistedOptions, ...rest);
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
