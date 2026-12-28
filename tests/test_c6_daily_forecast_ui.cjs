const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const sourcePath = path.join(__dirname, "..", "webui", "static", "lumo_c6_daily_forecast.js");
const source = fs.readFileSync(sourcePath, "utf8");

function node() {
  return {
    textContent: "", disabled: false, hidden: false, value: "B0", children: [], listeners: {},
    get childElementCount() { return this.children.length; },
    replaceChildren(...items) { this.children = [...items]; },
    appendChild(item) { this.children.push(item); return item; },
    addEventListener(name, callback) { this.listeners[name] = callback; },
  };
}

async function run() {
  const nodes = {
    c6DailyForecastCode: node(),
    c6DailyForecastLoadBars: node(),
    c6DailyForecastRun: node(),
    c6DailyForecastModel: node(),
    c6DailyForecastStatus: node(),
    c6DailyForecastResults: node(),
    c6DailyForecastFormalRun: node(),
    c6DailyForecastLoadModel: node(),
    c6DailyForecastEvaluate: node(),
    c6DailyForecastEvaluationStatus: node(),
    c6DailyAuthStatus: node(),
  };
  nodes.c6DailyForecastCode.value = "600000.SH";
  const dailyPayload = { period: "daily", available: true,
    records: Array.from({ length: 21 }, (_, index) => ({
      date: `2026-10-${String(index + 1).padStart(2, "0")}`,
      open: 10, high: 10.2, low: 9.8, close: 10, volume: 1000, amount: 10000,
    })),
    source: "eastmoney", data_as_of: "2026-10-21", data_received_at: "2026-10-31T01:00:00Z",
    cache_status: "fresh", cache_source: "fixture", data_stale: false,
    provenance_status: "caller_supplied_unverified", price_adjustment: "qfq",
    adjustment_contract: { adjustment_mode: "qfq", basis_reference_status: "known",
      basis_reference: "front_adjusted_as_of_2026-10-21",
      parameters: { adjustment_anchor_date: "2026-10-21" } },
    range_coverage: { complete: true, missing_ranges: [] },
    quoted: true, quote: { price: 99.99 }, quote_updated_at: "2026-10-31T02:00:00Z" };
  const quoteSnapshotInputs = [];
  const window = {
    __lumoC6KlineContext: { code: "600000.SH", payload: dailyPayload },
    lumoC6RenderQuoteSnapshot: (payload) => quoteSnapshotInputs.push(payload),
    dispatchEvent: () => true,
  };
  const sent = [];
  const successPayload = {
    success: true,
    status: "not_confirmed",
    compatibility_status: "not_confirmed",
    evidence_reasons: ["browser_supplied_rows_are_not_authenticated",
      "price_adjustment_basis_caller_supplied_unverified"],
    persisted: false,
    target_contract_compatibility: {
      structurally_compatible: true,
      p3_target_version: "daily-close-target-v1",
      f2_target_version: "close-session-return-v1",
    },
    forecast: {
      model_ref: { model_id: "zero-return-b0-v1" }, anchor: { date: "2026-10-21", price: 10 },
      horizon_results: [
        { horizon_sessions: 1, availability: "available", point_price: 10, point_return: 0, target_date: null },
        { horizon_sessions: 2, availability: "available", point_price: 10, point_return: 0, target_date: null },
        { horizon_sessions: 3, availability: "available", point_price: 10, point_return: 0, target_date: null },
      ],
    },
  };
  const evaluationPayload = {
    success: true,
    requested_forecast_denominator: 2,
    archive_scope: {
      selection: "newest_generated_at_then_forecast_id",
      selection_limit: 1000,
      total_validated_forecasts: 2,
      evaluated_forecasts: 2,
      omitted_forecasts: 0,
      truncated: false,
    },
    effect_status: "not_confirmed",
    acceptance_status: "not_accepted",
    models: [{ model_version: "B1@daily-v1", horizons: Object.fromEntries([0, 1, 2].map((valid, index) => {
      const band = {
        neutral_band_abs_pp: 1.5,
        valid_pair_denominator: valid,
        category_accuracy: valid ? 1 : null,
        predicted_category_counts: { up: valid, down: 0, neutral: 0 },
        actual_category_counts: { up: valid, down: 0, neutral: 0 },
        pure_directional_denominator: valid,
        pure_directional_hits: valid,
        exact_flat_counts: { actual_flat: 0, predicted_flat: 0, both_flat: 0, one_side_flat: 0 },
        momentum5_paired_denominator: 0,
        model_category_hits_on_common_pairs: 0,
        momentum5_category_hits_on_common_pairs: 0,
      };
      return [String(index + 1), {
        requested_denominator: 2,
        scored_denominator: valid,
        coverage: valid / 2,
        paired_review_v2: {
          valid_pair_denominator: valid,
          unpaired_reason_counts: valid < 2 ? { outcome_not_mature: 2 - valid } : {},
          neutral_band_sensitivity: [band],
        },
      }];
    })) }],
  };
  let fetchImpl = async (url, options) => {
    sent.push({ url, options });
    if (url === "/api/c6/model/load") {
      return { ok: true, status: 200, json: async () => ({ success: true,
        daily_archive_ready: true, model_info: { artifact_sha256: "a".repeat(64) } }) };
    }
    if (url === "/api/daily-forecast/run") {
      return { ok: false, status: 503, json: async () => ({ success: false,
        status: "unavailable", persisted: false, reasons: ["trusted_daily_evidence_resolver_not_configured"] }) };
    }
    if (url === "/api/daily-forecast/evaluation") {
      return { ok: true, status: 200, json: async () => evaluationPayload };
    }
    return {
      ok: true,
      status: 200,
      json: async () => successPayload,
    };
  };
  const fetch = (...args) => fetchImpl(...args);
  const document = { getElementById: (id) => nodes[id] || null, createElement: () => node() };
  vm.runInNewContext(source, { document, window, fetch, URLSearchParams,
    Event: class Event { constructor(type) { this.type = type; } },
  }, { filename: sourcePath });
  assert.equal(nodes.c6DailyForecastRun.disabled, false);
  await nodes.c6DailyForecastRun.listeners.click();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].url, "/api/daily-forecast/preview");
  const body = JSON.parse(sent[0].options.body);
  assert.equal(body.code, "600000.SH");
  assert.equal(body.model, "B0");
  assert.deepEqual(body.kline_payload, {
    period: "daily", records: dailyPayload.records, source: "eastmoney",
    data_received_at: "2026-10-31T01:00:00Z", cache_status: "fresh",
    cache_source: "fixture", data_stale: false,
    provenance_status: "caller_supplied_unverified", price_adjustment: "qfq",
  });
  assert.equal("quote" in body.kline_payload, false);
  assert.equal("quote_updated_at" in body.kline_payload, false);
  assert.match(nodes.c6DailyForecastStatus.textContent, /未确认/);
  assert.match(nodes.c6DailyForecastStatus.textContent,
    /P3\/F2 目标结构兼容（daily-close-target-v1 → close-session-return-v1）/);
  assert.match(nodes.c6DailyForecastStatus.textContent, /P3\/F2证据 not_confirmed/);
  assert.match(nodes.c6DailyForecastStatus.textContent, /浏览器日线未认证/);
  assert.match(nodes.c6DailyForecastStatus.textContent, /复权口径未核验/);
  assert.equal(nodes.c6DailyForecastResults.children.length, 3);
  assert.match(nodes.c6DailyForecastResults.children[0].textContent, /第 1 个交易日零漂移控制基线点位/);
  assert.match(nodes.c6DailyForecastResults.children[2].textContent, /零漂移控制基线点位：10\.000；参考涨跌 0\.00%/);
  assert.equal("innerHTML" in nodes.c6DailyForecastResults.children[0], false);

  const originalFetchImpl = fetchImpl;
  const b1Payload = JSON.parse(JSON.stringify(successPayload));
  b1Payload.forecast.model_ref.model_id = "legacy-drift-b1-v1";
  b1Payload.forecast.horizon_results.forEach((row, index) => {
    row.point_price = 10.1 + index * 0.1;
    row.point_return = row.point_price / 10 - 1;
  });
  nodes.c6DailyForecastModel.value = "B1";
  nodes.c6DailyForecastModel.listeners.change();
  assert.match(nodes.c6DailyForecastStatus.textContent, /B1 趋势漂移是研究对照点位/);
  fetchImpl = async (url) => ({ ok: true, status: 200, json: async () => b1Payload });
  await nodes.c6DailyForecastRun.listeners.click();
  assert.match(nodes.c6DailyForecastStatus.textContent, /B1 趋势漂移研究对照/);
  assert.match(nodes.c6DailyForecastResults.children[0].textContent, /趋势漂移对照点位：10\.100/);
  fetchImpl = originalFetchImpl;
  nodes.c6DailyForecastModel.value = "B0";
  nodes.c6DailyForecastModel.listeners.change();

  const overlaidPayload = {
    ...dailyPayload,
    records: dailyPayload.records.map((row) => ({ ...row, close: 10 })),
    quote: { price: 99.99, applied: true },
  };
  overlaidPayload.provider_last_bar = { ...overlaidPayload.records.at(-1) };
  overlaidPayload.records.at(-1).close = 99.99;
  window.__lumoC6KlineContext = { code: "600000.SH", payload: overlaidPayload };
  window.lumoC6DailyForecastContextChanged();
  await nodes.c6DailyForecastRun.listeners.click();
  const overlayPreview = JSON.parse(sent.at(-1).options.body);
  assert.equal(overlayPreview.kline_payload.records.at(-1).close, 10,
    "quote-applied display row is restored to the provider bar before preview submission");
  assert.equal("quote" in overlayPreview.kline_payload, false);
  assert.equal("quote_updated_at" in overlayPreview.kline_payload, false);

  const priorRequestCount = sent.length;
  const unrepairableOverlay = { ...overlaidPayload, provider_last_bar: undefined };
  window.__lumoC6KlineContext = { code: "600000.SH", payload: unrepairableOverlay };
  window.lumoC6DailyForecastContextChanged();
  await nodes.c6DailyForecastRun.listeners.click();
  assert.equal(sent.length, priorRequestCount,
    "preview fails closed if an applied quote has no original provider bar");
  assert.match(nodes.c6DailyForecastStatus.textContent, /quote_overlay_original_bar_unavailable/);
  window.__lumoC6KlineContext = { code: "600000.SH", payload: dailyPayload };
  window.lumoC6DailyForecastContextChanged();

  nodes.c6DailyForecastModel.value = "KRONOS";
  nodes.c6DailyForecastModel.listeners.change();
  assert.equal(nodes.c6DailyForecastRun.disabled, true,
    "local Kronos preview requires an explicitly loaded local model");
  assert.match(nodes.c6DailyForecastStatus.textContent, /加载本地 Kronos 固定权重后可运行未归档研究预览/);

  assert.equal(nodes.c6DailyForecastFormalRun.disabled, true,
    "Kronos remains excluded from formal output in the local no-login UI");
  assert.equal(nodes.c6DailyForecastEvaluate.disabled, false,
    "read-only archive evaluation is available in local mode without application login");
  assert.equal(nodes.c6DailyForecastLoadModel.disabled, false,
    "local research model loading is available without application login");
  nodes.c6DailyForecastModel.value = "B1";
  nodes.c6DailyForecastModel.listeners.change();
  assert.equal(nodes.c6DailyForecastFormalRun.disabled, false, "B1 must not require Kronos weights");
  nodes.c6DailyForecastModel.value = "B0";
  nodes.c6DailyForecastModel.listeners.change();
  assert.equal(nodes.c6DailyForecastFormalRun.disabled, false, "B0 must not require Kronos weights");
  nodes.c6DailyForecastModel.value = "KRONOS";
  nodes.c6DailyForecastModel.listeners.change();
  assert.equal(nodes.c6DailyForecastFormalRun.disabled, true, "Kronos research preview cannot replace a formally admitted model");
  assert.equal(nodes.c6DailyForecastEvaluate.disabled, false);
  await nodes.c6DailyForecastLoadModel.listeners.click();
  const modelLoad = sent.find((entry) => entry.url === "/api/c6/model/load");
  assert.ok(modelLoad, "model loader endpoint called");
  assert.deepEqual(JSON.parse(modelLoad.options.body), { model_key: "kronos-mini", device: "cpu" });
  assert.equal(modelLoad.options.headers.Authorization, undefined,
    "local same-origin requests do not invent an application bearer token");
  assert.equal(modelLoad.options.credentials, "same-origin",
    "model loader uses the local same-origin request path");
  assert.match(nodes.c6DailyAuthStatus.textContent, /Kronos-mini 已加载/);
  assert.equal(nodes.c6DailyForecastFormalRun.disabled, true,
    "loading the local research model does not grant formal forecast admission");
  assert.equal(nodes.c6DailyForecastRun.disabled, false,
    "a successfully loaded local model enables only the unarchived preview");
  await nodes.c6DailyForecastRun.listeners.click();
  const kronosSelectionPreview = JSON.parse(sent.at(-1).options.body);
  assert.equal(kronosSelectionPreview.model, "KRONOS",
    "Kronos selection runs the separate unarchived research path");
  assert.match(nodes.c6DailyForecastStatus.textContent, /本地模型研究预览；未归档、未正式准入/);
  fetchImpl = async (url, options) => {
    sent.push({ url, options });
    if (url === "/api/c6/model/load") return { ok: true, status: 200,
      json: async () => ({ success: true, daily_archive_ready: false,
        daily_archive_reason: "model_artifact_fingerprint_unavailable" }) };
    return { ok: true, status: 200, json: async () => successPayload };
  };
  await nodes.c6DailyForecastLoadModel.listeners.click();
  assert.equal(nodes.c6DailyForecastFormalRun.disabled, true,
    "HTTP success without a fingerprint must not enable formal prediction");
  assert.match(nodes.c6DailyAuthStatus.textContent, /model_artifact_fingerprint_unavailable/);
  fetchImpl = async (url, options) => {
    sent.push({ url, options });
    if (url === "/api/c6/model/load") return { ok: true, status: 200,
      json: async () => ({ success: true, daily_archive_ready: true,
        model_info: { artifact_sha256: "a".repeat(64) } }) };
    if (url === "/api/daily-forecast/evaluation") return { ok: true, status: 200, json: async () => evaluationPayload };
    if (url === "/api/daily-forecast/run") return { ok: false, status: 503,
      json: async () => ({ success: false, status: "unavailable", persisted: false,
        reasons: ["trusted_daily_evidence_resolver_not_configured"] }) };
    return { ok: true, status: 200, json: async () => successPayload };
  };
  await nodes.c6DailyForecastLoadModel.listeners.click();
  assert.equal(nodes.c6DailyForecastFormalRun.disabled, true,
    "a failed/reloaded research model never enables formal Kronos output");
  await nodes.c6DailyForecastEvaluate.listeners.click();
  const evaluationRequest = sent.find((entry) => entry.url === "/api/daily-forecast/evaluation");
  assert.ok(evaluationRequest, "read-only archive evaluation endpoint called");
  assert.equal(evaluationRequest.options.method, "GET");
  assert.equal(evaluationRequest.options.headers, undefined,
    "archive evaluation does not attach a synthetic bearer token");
  assert.equal(evaluationRequest.options.credentials, "same-origin");
  assert.match(nodes.c6DailyForecastEvaluationStatus.textContent, /本账户归档 2 条/);
  assert.match(nodes.c6DailyForecastEvaluationStatus.textContent, /B1@daily-v1 · 1日：总分母 2，标签状态 无标签状态记录，成熟可计分 0，覆盖 0.0%/);
  assert.match(nodes.c6DailyForecastEvaluationStatus.textContent, /2日：总分母 2，标签状态 无标签状态记录，成熟可计分 1，覆盖 50.0%/);
  assert.match(nodes.c6DailyForecastEvaluationStatus.textContent, /3日：总分母 2，标签状态 无标签状态记录，成熟可计分 2，覆盖 100.0%/);
  assert.match(nodes.c6DailyForecastEvaluationStatus.textContent, /未配对原因 outcome_not_mature:1/);
  assert.match(nodes.c6DailyForecastEvaluationStatus.textContent, /档案描述统计：本区只复盘已保存记录/);
  assert.match(nodes.c6DailyForecastEvaluationStatus.textContent, /预测效果：待成熟样本确认/);
  assert.match(nodes.c6DailyForecastEvaluationStatus.textContent, /不等于历史时点完整或预测效果已验证/);
  evaluationPayload.archive_scope = {
    selection: "newest_generated_at_then_forecast_id", selection_limit: 1000,
    total_validated_forecasts: 1005, evaluated_forecasts: 2,
    omitted_forecasts: 1003, truncated: true,
  };
  await nodes.c6DailyForecastEvaluate.listeners.click();
  assert.match(nodes.c6DailyForecastEvaluationStatus.textContent,
    /本账户归档 1005 条；本次评估最新 2 条，其余 1003 条未纳入本次统计/);
  delete evaluationPayload.archive_scope;
  await nodes.c6DailyForecastEvaluate.listeners.click();
  assert.match(nodes.c6DailyForecastEvaluationStatus.textContent,
    /本次评估 2 条；账户归档总数未提供/);
  nodes.c6DailyForecastModel.value = "B0";
  nodes.c6DailyForecastModel.listeners.change();
  await nodes.c6DailyForecastFormalRun.listeners.click();
  const formalRequest = sent.find((entry) => entry.url === "/api/daily-forecast/run");
  assert.ok(formalRequest, "formal forecast endpoint called");
  assert.equal(formalRequest.options.headers["Content-Type"], "application/json");
  assert.equal(formalRequest.options.headers.Authorization, undefined,
    "formal forecast uses the local same-origin request path without an application bearer token");
  assert.equal(formalRequest.options.credentials, "same-origin");
  const formalBody = JSON.parse(formalRequest.options.body);
  assert.deepEqual(Object.keys(formalBody).sort(), ["code", "model", "requested_end", "requested_start"]);
  assert.equal(formalBody.code, "600000.SH");
  assert.equal(formalBody.model, "B0", "formal archive remains on the separately admitted deterministic path");
  assert.equal(formalBody.requested_start, "2026-10-01");
  assert.match(nodes.c6DailyAuthStatus.textContent, /trusted_daily_evidence_resolver_not_configured/);
  assert.match(nodes.c6DailyAuthStatus.textContent, /服务器尚未安装管理员签名的数据源证据配置/);
  assert.match(nodes.c6DailyAuthStatus.textContent, /没有生成或归档预测/);
  assert.equal(nodes.c6DailyForecastResults.children.length, 0, "blocked formal run renders no forecast");
  window.__lumoC6KlineContext = { code: "600000.SH", payload: { period: "5m", available: true, records: [] } };
  window.lumoC6DailyForecastContextChanged();
  assert.equal(nodes.c6DailyForecastRun.disabled, true);
  assert.equal(nodes.c6DailyForecastResults.children.length, 0);
  assert.equal(quoteSnapshotInputs.at(-1).period, "5m",
    "quote display is independent from the 21-bar forecast-eligibility threshold");

  window.__lumoC6KlineContext = { code: "600000.SH", payload: dailyPayload };
  window.lumoC6DailyForecastContextChanged();
  assert.equal(quoteSnapshotInputs.at(-1), dailyPayload, "quote snapshot reads the K-line context for display only");
  fetchImpl = async () => ({
    ok: false, status: 503,
    json: async () => ({ success: false, error: "preview_unavailable" }),
  });
  await nodes.c6DailyForecastRun.listeners.click();
  assert.match(nodes.c6DailyForecastStatus.textContent, /preview_unavailable/);
  assert.equal(nodes.c6DailyForecastRun.disabled, false);

  fetchImpl = async (url, options) => {
    sent.push({ url, options });
    return { ok: true, status: 200, json: async () => ({ success: true, data: dailyPayload }) };
  };
  await nodes.c6DailyForecastLoadBars.listeners.click();
  assert.equal(sent.at(-1).url,
    "/api/stock-kline/600000.SH?period=daily&limit=120&purpose=three_day_forecast&prefer_adjusted=1");
  assert.equal(sent.at(-1).options.method, "GET");
  assert.equal(window.__lumoC6KlineContext.code, "600000.SH");
  assert.equal(quoteSnapshotInputs.at(-1), dailyPayload, "loaded K-lines refresh the separate quote display");
  assert.equal(nodes.c6DailyForecastRun.disabled, false);
  assert.match(nodes.c6DailyForecastStatus.textContent, /前复权日线/);

  const unverifiedPayload = { ...dailyPayload, price_adjustment: "unknown",
    adjustment_contract: null, range_coverage: { complete: false, missing_ranges: ["20261021"] },
    data_stale: true };
  fetchImpl = async () => ({ ok: true, status: 200,
    json: async () => ({ success: true, data: unverifiedPayload }) });
  await nodes.c6DailyForecastLoadBars.listeners.click();
  assert.equal(window.__lumoC6KlineContext, null,
    "unadjusted, stale, or incomplete rows must not become forecast preview input");
  assert.equal(nodes.c6DailyForecastRun.disabled, true);
  assert.match(nodes.c6DailyForecastStatus.textContent, /前复权口径、锚点或交易日覆盖未核验/);

  fetchImpl = async () => ({ ok: false, status: 503,
    json: async () => ({ success: false, error: "stock_kline_unavailable" }) });
  await nodes.c6DailyForecastLoadBars.listeners.click();
  assert.equal(window.__lumoC6KlineContext, null);
  assert.equal(quoteSnapshotInputs.at(-1), null, "failed K-line load clears stale quote display");
  assert.equal(nodes.c6DailyForecastRun.disabled, true);
  assert.match(nodes.c6DailyForecastStatus.textContent, /日线加载失败/);

  window.__lumoC6KlineContext = { code: "600000.SH", payload: dailyPayload };
  window.lumoC6DailyForecastContextChanged();
  let resolvePending;
  fetchImpl = () => new Promise((resolve) => { resolvePending = resolve; });
  const pending = nodes.c6DailyForecastRun.listeners.click();
  window.__lumoC6KlineContext = { code: "600000.SH", payload: { period: "5m", available: true, records: [] } };
  window.lumoC6DailyForecastContextChanged();
  resolvePending({ ok: true, status: 200, json: async () => successPayload });
  await pending;
  assert.equal(nodes.c6DailyForecastRun.disabled, true);
  assert.equal(nodes.c6DailyForecastResults.children.length, 0);
  assert.match(nodes.c6DailyForecastStatus.textContent, /先加载至少 21 根日线/);

  console.log("C6_DAILY_FORECAST_UI_OK scenarios=12");
}

run().catch((error) => { console.error(error); process.exitCode = 1; });
