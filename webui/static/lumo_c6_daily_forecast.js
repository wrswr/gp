/* Read-only P3 baseline preview. Every response is explicitly not_confirmed. */
(() => {
  "use strict";

  const runButton = document.getElementById("c6DailyForecastRun");
  const modelSelect = document.getElementById("c6DailyForecastModel");
  const codeInput = document.getElementById("c6DailyForecastCode");
  const loadBarsButton = document.getElementById("c6DailyForecastLoadBars");
  const status = document.getElementById("c6DailyForecastStatus");
  const results = document.getElementById("c6DailyForecastResults");
  const formalButton = document.getElementById("c6DailyForecastFormalRun");
  const loadModelButton = document.getElementById("c6DailyForecastLoadModel");
  const usernameInput = document.getElementById("c6DailyAuthUsername");
  const passwordInput = document.getElementById("c6DailyAuthPassword");
  const loginButton = document.getElementById("c6DailyAuthLogin");
  const logoutButton = document.getElementById("c6DailyAuthLogout");
  const authStatus = document.getElementById("c6DailyAuthStatus");
  const evaluationButton = document.getElementById("c6DailyForecastEvaluate");
  const evaluationStatus = document.getElementById("c6DailyForecastEvaluationStatus");
  if (!runButton || !modelSelect || !status || !results) return;

  let requestSequence = 0;
  let modelLoadSequence = 0;
  let sessionToken = null;
  let serverModelReady = false;

  function hasUsableContext() {
    const context = window.__lumoC6KlineContext;
    return context?.payload?.period === "daily"
      && context?.payload?.available === true
      && Array.isArray(context?.payload?.records)
      && context.payload.records.length >= 21;
  }

  function buildPreviewInput(payload) {
    // Keep the quote overlay on its display-only path. KlineService may have
    // applied it to the last visible bar, so restore the provider's pre-overlay
    // copy before sending any rows to the preview API.
    const fields = ["period", "records", "provider_last_bar", "source", "data_received_at",
      "cache_status", "cache_source", "data_stale", "provenance_status",
      "price_adjustment"];
    const preview = {};
    for (const field of fields) {
      if (Object.prototype.hasOwnProperty.call(payload, field)) preview[field] = payload[field];
    }
    if (Array.isArray(preview.records)) {
      preview.records = preview.records.map((row) =>
        row && typeof row === "object" ? { ...row } : row);
    }
    if (payload?.quote?.applied === true) {
      const last = preview.records?.at(-1);
      const original = preview.provider_last_bar;
      const dayOf = (row) => {
        const value = row && [row.date, row.timestamp, row.datetime, row.time]
          .find((item) => item !== undefined && item !== null && item !== "");
        return value === undefined ? "" : String(value).slice(0, 10);
      };
      if (!last || !original || typeof original !== "object"
          || !dayOf(last) || dayOf(last) !== dayOf(original)) {
        throw new Error("quote_overlay_original_bar_unavailable");
      }
      preview.records[preview.records.length - 1] = { ...original };
    }
    return preview;
  }

  function setContextChanged() {
    // Invalidate any in-flight result when the selected security or K-line
    // payload changes; never display a forecast calculated for stale context.
    requestSequence += 1;
    const usable = hasUsableContext();
    if (typeof window.lumoC6RenderQuoteSnapshot === "function") {
      window.lumoC6RenderQuoteSnapshot(window.__lumoC6KlineContext?.payload ?? null);
    }
    runButton.disabled = !usable;
    if (formalButton) formalButton.disabled = !usable || !sessionToken || (modelSelect.value === "KRONOS" && !serverModelReady);
    if (loadModelButton) loadModelButton.disabled = !sessionToken;
    if (evaluationButton) evaluationButton.disabled = !sessionToken;
    results.replaceChildren();
    if (!usable) {
      status.textContent = "先加载至少 21 根日线；仅生成研究基准预览，不做交易决策。";
    } else {
      status.textContent = modelSelect.value === "KRONOS"
        ? "Kronos 只能走登录后的服务端固定权重路径；此预览按钮仍只运行 B1 基准。来源、复权口径、日历和预测效果均未核验。"
        : "点击生成 B0/B1 日线基准。来源、复权口径、日历和预测效果均未核验。";
    }
  }

  function renderResponse(payload, formal = false) {
    results.replaceChildren();
    const forecast = payload?.forecast;
    if (!forecast || !Array.isArray(forecast.horizon_results)) {
      status.textContent = "接口未返回可展示的预测结果；状态保持未确认。";
      return;
    }
    const model = forecast.model_ref?.model_id || "P3";
    const anchor = forecast.anchor || {};
    const targetCrosswalk = payload?.target_contract_compatibility;
    const targetCompatibility = targetCrosswalk?.structurally_compatible === true
      ? `P3/F2 目标结构兼容（${targetCrosswalk.p3_target_version} → ${targetCrosswalk.f2_target_version}）`
      : "P3/F2 目标结构未确认";
    const evidenceLabels = {
      browser_supplied_rows_are_not_authenticated: "浏览器日线未认证",
      price_adjustment_basis_caller_supplied_unverified: "复权口径未核验",
      price_adjustment_basis_unverified: "复权口径未核验",
      exchange_calendar_not_confirmed: "交易日历未核验",
      feature_availability_not_attested: "特征可用时间未证明",
      forecast_quality_not_validated: "预测质量未验证",
      input_data_stale: "输入数据可能过期",
    };
    const evidenceReasons = Array.isArray(payload?.evidence_reasons)
      ? payload.evidence_reasons.map((reason) => evidenceLabels[reason] || "其他数据证据缺口")
      : [];
    const evidenceSummary = `P3/F2证据 ${payload?.compatibility_status || "not_confirmed"}`
      + (evidenceReasons.length ? `（${[...new Set(evidenceReasons)].join("、")}）` : "（来源、复权、日历和特征时间仍需核验）");
    const windowLabels = {
      available_history: "可见历史",
      recent_year: "最近一年",
      recent_20: "最近20根",
    };
    const windowRows = Array.isArray(forecast.horizon_window_diagnostics?.windows)
      ? forecast.horizon_window_diagnostics.windows : [];
    const windowSummary = windowRows.length
      ? `；历史窗口 ${windowRows.map((row) => {
        const label = windowLabels[row?.name] || row?.name || "未知窗口";
        const count = Number.isInteger(row?.bar_count) ? `${row.bar_count}根` : "数量未知";
        const range = row?.available_from && row?.available_through
          ? ` ${row.available_from}至${row.available_through}` : " 日期范围未知";
        return `${label}=${row?.status || "unknown"}/${count}${range}`;
      }).join("；")}`
      : "；历史窗口覆盖未返回";
    const formalLabel = formal
      ? `服务端预测已归档（${payload.archive?.forecast_id || forecast.forecast_id || "ID 未知"}）；效果未确认`
      : modelSelect.value === "KRONOS"
        ? "基准预览；未归档（Kronos 仅走正式服务端路径）"
        : "基准预览；未归档";
    status.textContent = `${model} ${formalLabel} · 锚点 ${anchor.date || "未知"} / ${anchor.price ?? "未知"} · 目标版本 ${forecast.target_contract?.version || "未知"} · 来源 ${forecast.input_ref?.source || "未知"} · 数据截止 ${forecast.input_evidence_ref?.decision_cutoff || "未核验"} · 请求 ${forecast.request_id || "未知"} · ${targetCompatibility} · ${evidenceSummary}${windowSummary}；准确率仍未确认。`;
    for (const row of forecast.horizon_results) {
      const item = document.createElement("li");
      const horizon = Number(row?.horizon_sessions ?? row?.target_horizon);
      const price = row?.point_price;
      const change = row?.point_return;
      item.textContent = `第 ${horizon} 个交易日${formal && modelSelect.value === "KRONOS" ? "预测值" : "基准值"}：${Number.isFinite(price) ? price.toFixed(3) : "不可用"}`
        + `；参考涨跌 ${Number.isFinite(change) ? `${(change * 100).toFixed(2)}%` : "不可用"}`
        + ((row?.target_date || row?.target_at)
          ? `；目标日期 ${row.target_date || row.target_at}`
          : "；目标日期未由权威日历确认");
      results.appendChild(item);
    }
  }

  runButton.addEventListener("click", async () => {
    const context = window.__lumoC6KlineContext;
    if (runButton.disabled || !context?.payload) return;
    const sequence = ++requestSequence;
    runButton.disabled = true;
    status.textContent = "正在生成只读基准预览…";
    results.replaceChildren();
    try {
      const response = await fetch("/api/daily-forecast/preview", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          code: context.code,
          // Browser K-lines are only eligible for the unarchived B0/B1
          // preview. Kronos runs only through the authenticated server path.
          model: modelSelect.value === "KRONOS" ? "B1" : modelSelect.value,
          kline_payload: buildPreviewInput(context.payload),
        }),
      });
      const payload = await response.json();
      if (sequence !== requestSequence) return;
      if (!response.ok || payload?.success !== true) {
        status.textContent = `基准预览不可用：${payload?.error || `HTTP ${response.status}`}；不产生或保存预测。`;
        return;
      }
      renderResponse(payload);
    } catch (error) {
      if (sequence === requestSequence) {
        status.textContent = `基准预览失败：${String(error?.message || error)}；不产生或保存预测。`;
      }
    } finally {
      if (sequence === requestSequence) runButton.disabled = !hasUsableContext();
    }
  });

  if (loadBarsButton && codeInput) {
    loadBarsButton.addEventListener("click", async () => {
      const code = String(codeInput.value || "").trim();
      if (!code || code.length > 32) {
        status.textContent = "请输入有效股票代码；尚未读取日线。";
        return;
      }
      loadBarsButton.disabled = true;
      status.textContent = `正在请求 ${code} 的日线…`;
      try {
        const response = await fetch(`/api/stock-kline/${encodeURIComponent(code)}?period=daily&limit=120`, {
          method: "GET", credentials: "same-origin", cache: "no-store",
          headers: { Accept: "application/json" },
        });
        const body = await response.json();
        const payload = body?.data;
        if (!response.ok || body?.success !== true || payload?.period !== "daily"
            || payload?.available !== true || !Array.isArray(payload?.records)) {
          throw new Error(body?.error || payload?.error || `HTTP ${response.status}`);
        }
        window.__lumoC6KlineContext = { code, payload };
        setContextChanged();
        status.textContent = `已加载 ${payload.records.length} 根日线；日线来源/复权口径仍未认证，预览不会归档。`;
      } catch (error) {
        window.__lumoC6KlineContext = null;
        setContextChanged();
        status.textContent = `日线加载失败：${error?.message || "请求异常"}；未生成预测。`;
      } finally {
        loadBarsButton.disabled = false;
      }
    });
    codeInput.addEventListener("change", () => {
      const context = window.__lumoC6KlineContext;
      if (context && context.code !== String(codeInput.value || "").trim()) {
        window.__lumoC6KlineContext = null;
        setContextChanged();
      }
    });
  }

  if (loginButton && usernameInput && passwordInput && authStatus) {
    loginButton.addEventListener("click", async () => {
      loginButton.disabled = true;
      authStatus.textContent = "正在登录…";
      try {
        const response = await fetch("/api/c6/auth/login", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username: usernameInput.value, password: passwordInput.value }),
          cache: "no-store",
        });
        const payload = await response.json();
        if (!response.ok || payload?.success !== true || typeof payload.access_token !== "string") {
          throw new Error(payload?.error || `HTTP ${response.status}`);
        }
        sessionToken = payload.access_token;
        serverModelReady = false;
        passwordInput.value = "";
        loginButton.hidden = true;
        if (logoutButton) logoutButton.hidden = false;
        if (evaluationButton) evaluationButton.disabled = false;
        authStatus.textContent = `已登录 ${payload.user?.username || "用户"}；令牌仅保存在当前页面内存`;
        setContextChanged();
      } catch (error) {
        sessionToken = null;
        if (evaluationButton) evaluationButton.disabled = true;
        authStatus.textContent = `登录失败：${error?.message || "请求异常"}`;
        setContextChanged();
      } finally {
        loginButton.disabled = false;
      }
    });
  }

  if (logoutButton && authStatus) {
    logoutButton.addEventListener("click", async () => {
      const token = sessionToken;
      sessionToken = null;
      modelLoadSequence += 1;
      serverModelReady = false;
      if (loadModelButton) loadModelButton.disabled = true;
      if (evaluationButton) evaluationButton.disabled = true;
      requestSequence += 1;
      try {
        if (token) await fetch("/api/c6/auth/logout", {
          method: "POST", headers: { Authorization: `Bearer ${token}` }, cache: "no-store",
        });
      } finally {
        logoutButton.hidden = true;
        if (loginButton) loginButton.hidden = false;
        authStatus.textContent = "已退出；正式预测需重新登录";
        setContextChanged();
      }
    });
  }

  if (loadModelButton && authStatus) {
    loadModelButton.addEventListener("click", async () => {
      const token = sessionToken;
      if (!token) return;
      const sequence = ++modelLoadSequence;
      loadModelButton.disabled = true;
      serverModelReady = false;
      if (formalButton) formalButton.disabled = true;
      authStatus.textContent = "正在服务端加载并核验 Kronos-mini 固定权重…";
      try {
        const response = await fetch("/api/c6/model/load", {
          method: "POST", credentials: "same-origin", cache: "no-store",
          headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
          body: JSON.stringify({ model_key: "kronos-mini", device: "cpu" }),
        });
        const payload = await response.json();
        if (sequence !== modelLoadSequence || token !== sessionToken) return;
        if (!response.ok || payload?.success !== true || payload?.daily_archive_ready !== true) {
          throw new Error(payload?.error || payload?.daily_archive_reason || `HTTP ${response.status}`);
        }
        serverModelReady = true;
        authStatus.textContent = `Kronos-mini 已加载；权重 ${payload.model_info?.artifact_sha256 || "哈希未知"}。真实效果未确认。`;
        setContextChanged();
      } catch (error) {
        if (sequence !== modelLoadSequence || token !== sessionToken) return;
        serverModelReady = false;
        authStatus.textContent = `Kronos-mini 加载失败：${error?.message || "请求异常"}；正式预测未启用。`;
        setContextChanged();
      } finally {
        if (sequence === modelLoadSequence) loadModelButton.disabled = !sessionToken;
      }
    });
  }

  const reviewButton = document.getElementById("c6DailyReviewRun");
  if (reviewButton && authStatus) reviewButton.addEventListener("click", async () => {
    const context = window.__lumoC6KlineContext;
    const token = sessionToken;
    if (!token || !context?.code) {
      authStatus.textContent = "请先登录账户并加载股票行情。";
      return;
    }
    const anchor = document.getElementById("c6DailyReviewAnchor")?.value || "";
    const exchange = document.getElementById("c6DailyReviewExchange")?.value || "";
    if (!exchange) { authStatus.textContent = "请明确选择证券交易所；证券身份仍由服务端证据校验。"; return; }
    const sequence = ++requestSequence;
    reviewButton.disabled = true;
    authStatus.textContent = "正在从服务器读取行情、计算因子并保存研判证据…";
    try {
      const response = await fetch("/api/daily-forecast", {
        method: "POST", cache: "no-store",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ code: context.code, exchange, mode: anchor ? "historical" : "current",
          ...(anchor ? { anchor_date: anchor } : {}),
          request_id: `review-${Date.now()}-${Math.random().toString(16).slice(2)}`,
          model_id: "legacy-drift-b1-v1" }),
      });
      const payload = await response.json();
      if (sequence !== requestSequence || token !== sessionToken) return;
      const data = payload?.data;
      if (!response.ok || !payload?.success) {
        const reasons = data?.reason_codes || [payload?.error?.code || `HTTP ${response.status}`];
        authStatus.textContent = `本次研判未形成可用归档：${reasons.join("；")}。`;
        return;
      }
      authStatus.textContent = `${data.code} 研判已归档；${anchor ? "历史重建" : "当前研判"}，预测效果未确认。`;
      results.replaceChildren();
      for (const row of data.daily_forecast?.horizon_results || []) {
        const item = document.createElement("li");
        item.textContent = `第${row.horizon_sessions}个有效交易日：${row.availability === "available" && Number.isFinite(row.point_return) ? (row.point_return * 100).toFixed(2) + "%（B1基准情景）" : "证据不足"}`;
        results.appendChild(item);
      }
    } catch (_) {
      if (sequence === requestSequence) authStatus.textContent = "研判请求失败，请重试或查看任务记录。";
    } finally { reviewButton.disabled = false; }
  });

  const formalRunReasonLabels = {
    trusted_daily_evidence_resolver_not_configured: "服务器尚未安装管理员签名的数据源证据配置",
    trusted_daily_evidence_resolution_failed: "可信日线证据解析服务暂时不可用",
    trusted_daily_evidence_unavailable: "当前请求范围没有可用的可信日线证据",
    daily_storage_open_failed: "账户日线存储暂时不可用",
    daily_input_read_failed: "账户日线输入读取失败",
    daily_forecast_generation_failed: "三日预测生成服务暂时不可用",
    kronos_daily_inference_unavailable: "Kronos 日预测服务暂时不可用",
    daily_snapshot_persist_failed: "三日预测归档暂时不可用",
    request_identity_context_unverified: "登录身份尚未通过服务端核验",
    kronos_daily_runner_not_configured: "Kronos 日预测运行器尚未就绪",
    kronos_model_identity_unavailable: "Kronos 模型或分词器缺少可核验的版本身份",
    daily_input_not_admitted: "日线输入未通过正式预测准入",
    target_calendar_evidence_missing: "缺少已签名的目标交易日历",
    p3_forecast_not_fully_resolved: "预测目标合同尚未完整解析",
  };

  if (formalButton && authStatus) {
    formalButton.addEventListener("click", async () => {
      const context = window.__lumoC6KlineContext;
      const token = sessionToken;
      if (formalButton.disabled || !context?.payload || !token || (modelSelect.value === "KRONOS" && !serverModelReady)) return;
      const dates = context.payload.records.map((row) => String(row?.date || "").slice(0, 10))
        .filter((day) => /^\d{4}-\d{2}-\d{2}$/.test(day)).sort();
      if (dates.length < 21) {
        authStatus.textContent = "已加载日线日期不足；正式预测请求未发送。";
        return;
      }
      const sequence = ++requestSequence;
      formalButton.disabled = true;
      authStatus.textContent = "正在请求服务端可信数据准入；浏览器行情行不会作为正式输入…";
      try {
        const response = await fetch("/api/daily-forecast/run", {
          method: "POST", credentials: "same-origin", cache: "no-store",
          headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
          body: JSON.stringify({ code: context.code, requested_start: dates[0],
            requested_end: dates[dates.length - 1], model: modelSelect.value }),
        });
        const payload = await response.json();
        if (sequence !== requestSequence || token !== sessionToken) return;
        if (!response.ok || payload?.success !== true) {
          const reasons = Array.isArray(payload?.reasons)
            ? [...new Set(payload.reasons.map((reason) => {
              const code = String(reason);
              const label = formalRunReasonLabels[code];
              return label ? `${label}（${code}）` : code;
            }))].join("、")
            : `HTTP ${response.status}`;
          authStatus.textContent = `正式预测未运行/未归档：${reasons}。没有生成或归档预测。`;
          return;
        }
        renderResponse(payload, true);
        authStatus.textContent = payload.forecast_accuracy_confirmed === true
          ? "正式预测已归档；效果证据已确认。"
          : "正式预测已归档，但真实预测效果仍未确认。";
      } catch (error) {
        if (sequence === requestSequence) authStatus.textContent = `正式预测请求失败：${error?.message || "请求异常"}`;
      } finally {
        if (sequence === requestSequence) formalButton.disabled = !hasUsableContext() || !sessionToken || !serverModelReady;
      }
    });
  }

  if (evaluationButton && evaluationStatus) {
    evaluationButton.addEventListener("click", async () => {
      const token = sessionToken;
      if (!token || evaluationButton.disabled) return;
      evaluationButton.disabled = true;
      evaluationStatus.textContent = "正在只读检查当前账户的预测归档…";
      try {
        const response = await fetch("/api/daily-forecast/evaluation", {
          method: "GET", credentials: "same-origin", cache: "no-store",
          headers: { Authorization: `Bearer ${token}` },
        });
        const payload = await response.json();
        if (token !== sessionToken) return;
        if (!response.ok || payload?.success !== true) {
          throw new Error(payload?.error || `HTTP ${response.status}`);
        }
        const count = Number(payload.requested_forecast_denominator);
        const scope = payload.archive_scope;
        const total = scope?.total_validated_forecasts;
        const validScope = Number.isSafeInteger(count) && count >= 0
          && Number.isSafeInteger(total) && total >= count
          && scope?.evaluated_forecasts === count
          && scope?.omitted_forecasts === total - count
          && scope?.truncated === (total > count);
        const scopeText = validScope
          ? `本账户归档 ${total} 条；本次评估最新 ${count} 条${total > count ? `，其余 ${total - count} 条未纳入本次统计` : "，已覆盖本次扫描的全部归档"}`
          : `本次评估 ${Number.isFinite(count) ? count : 0} 条；账户归档总数未提供`;
        const modelLines = (Array.isArray(payload.models) ? payload.models : []).flatMap((model) =>
          [1, 2, 3].map((horizon) => {
            const metric = model?.horizons?.[String(horizon)] || {};
            const modelLabel = model.model_label || [model.model_id, model.model_version].filter(Boolean).join(" · ") || model.model_version || "模型未知";
            return `${modelLabel} · ${horizon}日：已评分 ${Number(metric.scored_denominator || 0)}/${Number(metric.requested_denominator || 0)}，覆盖 ${(Number(metric.coverage || 0) * 100).toFixed(1)}%`;
          }));
        const effectStatus = payload.effect_status === "not_confirmed"
          ? "待成熟样本确认"
          : (payload.effect_status || "状态未知");
        evaluationStatus.textContent = `${scopeText}；本地归档可用于开发研究；预测效果：${effectStatus}。${modelLines.join("；") || "暂无可评估归档"}。数据可用于开发不等于历史时点完整或预测效果已验证。`;
      } catch (error) {
        if (token === sessionToken) evaluationStatus.textContent = `归档评估失败：${error?.message || "请求异常"}；没有修改归档。`;
      } finally {
        if (token === sessionToken) evaluationButton.disabled = false;
      }
    });
  }

  window.lumoC6DailyForecastContextChanged = setContextChanged;
  modelSelect.addEventListener("change", setContextChanged);
  setContextChanged();
})();
