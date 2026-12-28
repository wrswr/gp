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
  const authStatus = document.getElementById("c6DailyAuthStatus");
  const evaluationButton = document.getElementById("c6DailyForecastEvaluate");
  const evaluationStatus = document.getElementById("c6DailyForecastEvaluationStatus");
  if (!runButton || !modelSelect || !status || !results) return;

  let requestSequence = 0;
  let modelLoadSequence = 0;
  let sessionGeneration = 0;
  window.lumoReviewSessionGeneration = () => sessionGeneration;
  let serverModelReady = false;
  const targetForecastCache = new Map();

  window.lumoC6LoadTargetForecasts = async (code, targetDates) => {
    const dates = Array.isArray(targetDates) ? targetDates.map(String) : [];
    if (!/^\d{6}$/.test(String(code || "")) || dates.length < 1 || dates.length > 6) {
      return { success: false, status: "invalid_request", error: "daily_forecast_target_request_invalid" };
    }
    const cacheKey = `${code}:${dates.slice().sort().join(",")}`;
    if (targetForecastCache.has(cacheKey)) return targetForecastCache.get(cacheKey);
    const query = new URLSearchParams({ code: String(code), target_dates: dates.join(",") });
    const response = await fetch(`/api/daily-forecast/target-history?${query.toString()}`, {
      method: "GET", credentials: "same-origin", cache: "no-store",
    });
    const payload = await response.json();
    if (!response.ok || payload?.success !== true) {
      return { success: false, status: "unavailable", error: payload?.error || `HTTP ${response.status}` };
    }
    targetForecastCache.set(cacheKey, payload);
    return payload;
  };

  function hasUsableContext() {
    const context = window.__lumoC6KlineContext;
    const payload = context?.payload;
    const contract = payload?.adjustment_contract;
    const records = payload?.records;
    return payload?.period === "daily"
      && payload?.available === true
      && Array.isArray(records)
      && records.length >= 21
      && payload?.price_adjustment === "qfq"
      && contract?.adjustment_mode === "qfq"
      && contract?.basis_reference_status === "known"
      && String(contract?.basis_reference || "").startsWith("front_adjusted_as_of_")
      && payload?.range_coverage?.complete === true
      && payload?.data_stale !== true;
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
    const kronosSelected = modelSelect.value === "KRONOS";
    runButton.disabled = !usable || (kronosSelected && !serverModelReady);
    if (formalButton) formalButton.disabled = !usable || kronosSelected;
    if (loadModelButton) loadModelButton.disabled = false;
    if (evaluationButton) evaluationButton.disabled = false;
    results.replaceChildren();
    if (!usable) {
      status.textContent = "先加载至少 21 根日线；仅生成研究基准预览，不做交易决策。";
    } else {
      const selectedModel = String(modelSelect.value || "B0").toUpperCase();
      status.textContent = selectedModel === "KRONOS"
        ? (serverModelReady
          ? "Kronos 本地预训练模型仅生成未归档研究预览；未通过正式准入，不参与正式预测、评分或推荐。"
          : "加载本地 Kronos 固定权重后可运行未归档研究预览；该模型未通过正式准入。")
        : selectedModel === "B1"
          ? "B1 趋势漂移是研究对照点位，不代表已验证方向或优于 B0；来源、复权口径、日历和预测效果仍需核验。"
          : "B0 是零漂移控制点位基线，不判断涨跌；来源、复权口径、日历和预测效果仍需核验。";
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
    const modelId = String(model).toLowerCase();
    const modelLabel = modelId === "zero-return-b0-v1"
      ? "B0 零漂移控制基线"
      : modelId === "legacy-drift-b1-v1"
        ? "B1 趋势漂移研究对照"
        : modelId.includes("kronos")
          ? "Kronos 本地研究模型"
          : String(model);
    const featureAudit = forecast.model_ref?.input_feature_audit;
    const featureLabels = {
      open: "开盘价", high: "最高价", low: "最低价", close: "收盘价", volume: "成交量",
      amount: "成交额", index: "指数", sector: "行业/板块", news: "公告/资讯",
      money_flow: "资金流",
    };
    const featureList = (value) => Array.isArray(value)
      ? value.map((feature) => feature === "volume" && featureAudit?.volume_unit === "shares"
        ? "成交量（股）" : (featureLabels[feature] || feature)).join("、")
      : "";
    const featureAuditParts = [];
    if (featureAudit) {
      const pointFeatures = featureList(featureAudit.used_for_point_estimate) || featureList(featureAudit.used);
      const uncertaintyFeatures = featureList(featureAudit.used_for_uncertainty);
      const availableFeatures = featureList(featureAudit.available_in_input);
      const unavailableFeatures = featureList(featureAudit.unavailable_in_input);
      const unusedFeatures = featureList(featureAudit.unused_available);
      const excludedFeatures = featureList(featureAudit.not_in_model_input)
        || featureList(Object.keys(featureAudit.excluded || {}));
      if (pointFeatures) featureAuditParts.push(`点估计使用 ${pointFeatures}`);
      if (uncertaintyFeatures) featureAuditParts.push(`波动区间使用 ${uncertaintyFeatures}`);
      if (availableFeatures) featureAuditParts.push(`本次输入包含 ${availableFeatures}`);
      if (unavailableFeatures) featureAuditParts.push(`本次输入缺失或不完整 ${unavailableFeatures}`);
      if (unusedFeatures) featureAuditParts.push(`输入中有但模型未使用 ${unusedFeatures}`);
      if (excludedFeatures) featureAuditParts.push(`模型未接入 ${excludedFeatures}`);
    }
    const modelInputSummary = featureAuditParts.length
      ? `；模型输入审计：${featureAuditParts.join("；")}`
      : "；模型实际输入因子审计未返回";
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
      ? `服务端快照已归档（${payload.archive?.forecast_id || forecast.forecast_id || "ID 未知"}）；效果未确认`
      : modelSelect.value === "KRONOS"
        ? "本地模型研究预览；未归档、未正式准入"
        : `${modelLabel}预览；未归档`;
    status.textContent = `${modelLabel} · ${formalLabel} · 锚点 ${anchor.date || "未知"} / ${anchor.price ?? "未知"} · 目标版本 ${forecast.target_contract?.version || "未知"} · 来源 ${forecast.input_ref?.source || "未知"} · 数据截止 ${forecast.input_evidence_ref?.decision_cutoff || "未核验"} · 请求 ${forecast.request_id || "未知"} · ${targetCompatibility} · ${evidenceSummary}${modelInputSummary}${windowSummary}；预测效果仍未确认。`;
    for (const row of forecast.horizon_results) {
      const item = document.createElement("li");
      const horizon = Number(row?.horizon_sessions ?? row?.target_horizon);
      const price = row?.point_price;
      const change = row?.point_return;
      const valueLabel = modelSelect.value === "KRONOS"
        ? "研究模型点位"
        : modelId === "legacy-drift-b1-v1" ? "趋势漂移对照点位" : "零漂移控制基线点位";
      item.textContent = `第 ${horizon} 个交易日${valueLabel}：${Number.isFinite(price) ? price.toFixed(3) : "不可用"}`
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
          // The browser rows are untrusted and the preview is never archived.
          // Kronos is a local research-only run, separate from formal output.
          model: modelSelect.value,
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
        const query = new URLSearchParams({
          period: "daily",
          limit: "120",
          purpose: "three_day_forecast",
          prefer_adjusted: "1",
        });
        const response = await fetch(`/api/stock-kline/${encodeURIComponent(code)}?${query}`, {
          method: "GET", credentials: "same-origin", cache: "no-store",
          headers: { Accept: "application/json" },
        });
        const body = await response.json();
        const payload = body?.data;
        const adjustment = payload?.adjustment_contract;
        if (!response.ok || body?.success !== true || payload?.period !== "daily"
            || payload?.available !== true || !Array.isArray(payload?.records)
            || payload?.price_adjustment !== "qfq"
            || adjustment?.basis_reference_status !== "known"
            || payload?.range_coverage?.complete !== true
            || payload?.data_stale === true) {
          const missing = Array.isArray(payload?.range_coverage?.missing_ranges)
            ? payload.range_coverage.missing_ranges.join(", ")
            : String(payload?.missing_ranges || "");
          if (body?.success === true && payload?.available === true) {
            throw new Error(`前复权口径、锚点或交易日覆盖未核验${missing ? `；缺口 ${missing}` : ""}`);
          }
          throw new Error(body?.error || payload?.error || `HTTP ${response.status}`);
        }
        window.__lumoC6KlineContext = { code, payload };
        setContextChanged();
        const source = payload.source || "未知来源";
        const asOf = payload.data_as_of || payload.records.at(-1)?.date || "未知日期";
        const anchor = adjustment.parameters?.adjustment_anchor_date || adjustment.basis_reference;
        status.textContent = `已加载 ${payload.records.length} 根 ${source} 前复权日线，截至 ${asOf}（锚点 ${anchor}）；仅生成不归档的研究预览，预测效果未确认。`;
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

  if (loadModelButton && authStatus) {
    loadModelButton.addEventListener("click", async () => {
      const token = sessionGeneration;
      const sequence = ++modelLoadSequence;
      loadModelButton.disabled = true;
      serverModelReady = false;
      if (formalButton) formalButton.disabled = true;
      authStatus.textContent = "正在服务端加载并核验 Kronos-mini 固定权重…";
      try {
        const response = await fetch("/api/c6/model/load", {
          method: "POST", credentials: "same-origin", cache: "no-store",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model_key: "kronos-mini", device: "cpu" }),
        });
        const payload = await response.json();
        if (sequence !== modelLoadSequence || token !== sessionGeneration) return;
        if (!response.ok || payload?.success !== true || payload?.daily_archive_ready !== true) {
          throw new Error(payload?.error || payload?.daily_archive_reason || `HTTP ${response.status}`);
        }
        serverModelReady = true;
        authStatus.textContent = `Kronos-mini 已加载；权重 ${payload.model_info?.artifact_sha256 || "哈希未知"}。真实效果未确认。`;
        setContextChanged();
      } catch (error) {
        if (sequence !== modelLoadSequence || token !== sessionGeneration) return;
        serverModelReady = false;
        authStatus.textContent = `Kronos-mini 加载失败：${error?.message || "请求异常"}；研究预览不可用，正式预测未启用。`;
        setContextChanged();
      } finally {
        if (sequence === modelLoadSequence) loadModelButton.disabled = false;
      }
    });
  }

  const reviewButton = document.getElementById("c6DailyReviewRun");
  if (reviewButton && authStatus) reviewButton.addEventListener("click", async () => {
    const context = window.__lumoC6KlineContext;
    const token = sessionGeneration;
    if (!context?.code) {
      authStatus.textContent = "请先加载股票行情。";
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
        credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: context.code, exchange, mode: anchor ? "historical" : "current",
          ...(anchor ? { anchor_date: anchor } : {}),
          request_id: `review-${Date.now()}-${Math.random().toString(16).slice(2)}`,
          model_id: "zero-return-b0-v1" }),
      });
      const payload = await response.json();
      if (sequence !== requestSequence || token !== sessionGeneration) return;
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
        item.textContent = `第${row.horizon_sessions}个有效交易日：${row.availability === "available" && Number.isFinite(row.point_return) ? (row.point_return * 100).toFixed(2) + "%（B0零漂移点位基线；不判断涨跌，效果仍待前瞻验证）" : "证据不足"}`;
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
    request_identity_context_unverified: "本机运行身份上下文尚未通过服务端核验",
    kronos_daily_runner_not_configured: "Kronos 日预测运行器尚未就绪",
    kronos_model_identity_unavailable: "Kronos 模型或分词器缺少可核验的版本身份",
    kronos_not_admitted_for_formal_forecast: "Kronos 尚未通过正式预测准入，仅可用于未归档研究预览",
    daily_input_not_admitted: "日线输入未通过正式预测准入",
    target_calendar_evidence_missing: "缺少已签名的目标交易日历",
    p3_forecast_not_fully_resolved: "预测目标合同尚未完整解析",
  };

  if (formalButton && authStatus) {
    formalButton.addEventListener("click", async () => {
      const context = window.__lumoC6KlineContext;
      const token = sessionGeneration;
      if (formalButton.disabled || !context?.payload || modelSelect.value === "KRONOS") return;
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
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: context.code, requested_start: dates[0],
            requested_end: dates[dates.length - 1], model: modelSelect.value }),
        });
        const payload = await response.json();
        if (sequence !== requestSequence || token !== sessionGeneration) return;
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
      if (sequence === requestSequence) formalButton.disabled = !hasUsableContext() || modelSelect.value === "KRONOS";
      }
    });
  }

  if (evaluationButton && evaluationStatus) {
    evaluationButton.addEventListener("click", async () => {
      const token = sessionGeneration;
      if (evaluationButton.disabled) return;
      evaluationButton.disabled = true;
      evaluationStatus.textContent = "正在只读检查当前账户的预测归档…";
      try {
        const jobStorageKey = "lumo.dailyForecastArchiveEvaluationJob";
        let rememberedJobId = "";
        try { rememberedJobId = sessionStorage.getItem(jobStorageKey) || ""; } catch (_) {}
        let payload;
        if (rememberedJobId) {
          payload = { success: true, job_id: rememberedJobId, status: "running" };
        } else {
          const response = await fetch("/api/daily-forecast/evaluation", {
            method: "GET", credentials: "same-origin", cache: "no-store",
          });
          payload = await response.json();
          if (!response.ok || payload?.success !== true) {
            throw new Error(payload?.error || `HTTP ${response.status}`);
          }
        }
        if (token !== sessionGeneration) return;
        if (payload.job_id) {
          const jobId = payload.job_id;
          try { sessionStorage.setItem(jobStorageKey, jobId); } catch (_) {}
          const deadline = Date.now() + 120000;
          let job = { id: jobId, status: payload.status, progress: payload.progress };
          while (["queued", "running"].includes(job.status) && Date.now() < deadline) {
            const progress = job.progress || {};
            const completed = progress.completed;
            const total = progress.total;
            evaluationStatus.textContent = Number.isFinite(Number(total))
              ? `归档复盘处理中：${Number(completed || 0)}/${Number(total)} 条（${jobId}）`
              : `归档复盘处理中，正在检查归档总量（${jobId}）`;
            await new Promise((resolve) => setTimeout(resolve, 500));
            const statusResponse = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, {
              method: "GET", credentials: "same-origin", cache: "no-store",
            });
            const statusPayload = await statusResponse.json();
            if (!statusResponse.ok || !statusPayload?.job) {
              if (statusResponse.status === 404) {
                try { sessionStorage.removeItem(jobStorageKey); } catch (_) {}
              }
              throw new Error(statusPayload?.error || `HTTP ${statusResponse.status}`);
            }
            job = statusPayload.job;
          }
          if (["queued", "running"].includes(job.status)) {
            evaluationStatus.textContent = `归档复盘仍在后台运行（${jobId}）。再次点击会接续同一任务。`;
            return;
          }
          if (job.status !== "completed" && job.status !== "finished") {
            try { sessionStorage.removeItem(jobStorageKey); } catch (_) {}
            throw new Error(job.error || `归档复盘任务终态异常：${job.status || "未知"}`);
          }
          try { sessionStorage.removeItem(jobStorageKey); } catch (_) {}
          payload = job.result;
          if (!payload || typeof payload !== "object") throw new Error("归档复盘任务缺少结果");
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
        const timing = payload.generation_timing?.by_horizon?.["1"]?.counts;
        const timingKeys = ["before_target_open", "target_day_0930_to_1500", "target_day_1500_or_later", "after_target_day", "unknown"];
        const timingText = timing && timingKeys.every((key) => Number.isSafeInteger(timing[key]))
          ? `T+1生成时点（上海时区，档案描述）：目标开盘前 ${timing.before_target_open}，目标日09:30至15:00 ${timing.target_day_0930_to_1500}，目标日15:00后 ${timing.target_day_1500_or_later}，目标日后 ${timing.after_target_day}，未知 ${timing.unknown}。`
          : "T+1生成时点分布未知。";
        const descriptiveOnly = "档案描述统计：本区只复盘已保存记录，不产生正式有效分母。目标日开盘后生成的记录属于盘中研究；开盘前记录也须另有冻结准入才能进入正式前瞻。";
        const modelLines = (Array.isArray(payload.models) ? payload.models : []).flatMap((model) =>
          [1, 2, 3].map((horizon) => {
            const metric = model?.horizons?.[String(horizon)] || {};
            const modelLabel = model.model_label || [model.model_id, model.model_version].filter(Boolean).join(" · ") || model.model_version || "模型未知";
            const v2 = metric.paired_review_v2 || {};
            const band = (Array.isArray(v2.neutral_band_sensitivity) ? v2.neutral_band_sensitivity : []).find((item) => item.neutral_band_abs_pp === 1.5) || {};
            const pure = band.pure_directional_denominator ? `${band.pure_directional_hits}/${band.pure_directional_denominator}` : "无非零方向配对";
            const flat = band.exact_flat_counts || {};
            const flatText = `精确平盘 实${Number(flat.actual_flat || 0)}/预${Number(flat.predicted_flat || 0)}`;
            const momentum = `${Number(band.momentum5_paired_denominator || 0)}/${Number(v2.valid_pair_denominator || 0)}`;
            const pairN = Number(band.momentum5_paired_denominator || 0);
            const paired = `同配对分类命中：模型 ${Number(band.model_category_hits_on_common_pairs || 0)}/${pairN}，动量 ${Number(band.momentum5_category_hits_on_common_pairs || 0)}/${pairN}`;
            const pc = band.predicted_category_counts || {};
            const ac = band.actual_category_counts || {};
            const categories = `预测强/弱/震荡 ${Number(pc.up || 0)}/${Number(pc.down || 0)}/${Number(pc.neutral || 0)}；实际 ${Number(ac.up || 0)}/${Number(ac.down || 0)}/${Number(ac.neutral || 0)}`;
            const missing = Object.entries(v2.unpaired_reason_counts || {}).map(([reason, count]) => `${reason}:${Number(count)}`).join(", ") || "无缺失配对原因";
            const category = band.category_accuracy == null ? "—" : `${(Number(band.category_accuracy) * 100).toFixed(1)}%`;
            const requestedN = Number(metric.requested_denominator || 0);
            const labelStates = Object.entries(metric.label_state_counts || {}).map(([state, value]) => `${state}:${Number(value)}`).join(", ") || "无标签状态记录";
            const coverage = requestedN ? `${(Number(v2.valid_pair_denominator || 0) / requestedN * 100).toFixed(1)}%` : "—";
            return `${modelLabel} · ${horizon}日：总分母 ${requestedN}，标签状态 ${labelStates}，成熟可计分 ${Number(v2.valid_pair_denominator || 0)}，覆盖 ${coverage}；1.5%中性带分类 ${category}（${categories}），非零纯方向 ${pure}，${flatText}，冻结5日动量配对 ${momentum}，${paired}；未配对原因 ${missing}`;
          }));
        const effectStatus = payload.effect_status === "not_confirmed"
          ? "待成熟样本确认"
          : (payload.effect_status || "状态未知");
        evaluationStatus.textContent = `${descriptiveOnly}${timingText}${scopeText}；辅助趋势复盘不参与生产准入；预测效果：${effectStatus}。${modelLines.join("；") || "暂无可评估归档"}。数据可用于开发不等于历史时点完整或预测效果已验证。`;
      } catch (error) {
        if (token === sessionGeneration) evaluationStatus.textContent = `归档评估失败：${error?.message || "请求异常"}；没有修改归档。`;
      } finally {
        if (token === sessionGeneration) evaluationButton.disabled = false;
      }
    });
  }

  window.lumoC6DailyForecastContextChanged = setContextChanged;
  modelSelect.addEventListener("change", setContextChanged);
  setContextChanged();
  try {
    if (evaluationButton && evaluationStatus
        && sessionStorage.getItem("lumo.dailyForecastArchiveEvaluationJob")) {
      evaluationButton.click();
    }
  } catch (_) {}
})();
