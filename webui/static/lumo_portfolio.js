/* C5 portfolio view adapter. The host supplies explicit build context/payload. */
(function (global) {
  "use strict";

  const DEFAULTS = Object.freeze({
    historyListUrl: "/api/portfolio/query-save-history?limit=50&offset=0",
    historyPreviewUrl: (id, asOf) => `/api/portfolio/query-save-history/${encodeURIComponent(id)}/preview?as_of=${encodeURIComponent(asOf)}`,
    buildUrl: "/api/portfolio/build",
    portfolioUrl: (id) => `/api/portfolio/${encodeURIComponent(id)}`,
    reviewUrl: (id) => `/api/portfolio/${encodeURIComponent(id)}/review`,
    pollIntervalMs: 1500,
    maxPollAttempts: 120,
    timeoutMs: 90000,
  });
  const CANDIDATE_SCHEMA = "portfolio-candidate-snapshot-v1";
  const HISTORY_ID_PATTERN = /^[0-9a-f]{32}$/;
  const AS_OF_PATTERN = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$/;
  const BUILD_OBJECT_FIELDS = ["returns", "risk_config", "constraints", "search", "forecast_inputs", "scenario_inputs"];
  const BUILD_STRING_FIELDS = ["source_id", "source_kind", "as_of", "allocation_method"];
  const SCREENER_EVIDENCE_LIMITATIONS = Object.freeze([
    "当前筛选响应提供 stocks、base_count、total_matched、returned、dates、notes 和 updated_at；没有候选快照 ID/hash、source_total、complete 或 truncated 凭据。计数可展示，但不能据此认证完整候选分母。",
    "stocks 行提供筛选/行情字段（包括 opp_score），不提供 C1 所需的 assessment_ref、研判 score、status 或逐行 received_at；opp_score 不能替代研判分。",
    "当前页面筛选请求默认 limit=100（模板没有 scrLimit 控件）；returned 小于 total_matched 时结果被截断。启用技术/量化条件且候选超过 300 只时，筛选服务还可能只评估前 300 只。",
    "updated_at 是响应生成时间，不等同于候选研判或行情来源的 as_of。",
    "浏览器只检查 assessment_ref 字段与快照结构，不认证研判引用、快照哈希或用户归属；这些必须由服务端按当前用户作用域从权威来源解析。",
  ]);
  const REASON_LABELS = Object.freeze({
    trusted_user_scope_required: "无法确认当前用户范围",
    portfolio_request_fields_missing: "组合请求缺少必需字段",
    portfolio_request_fields_invalid: "组合请求字段类型或内容无效",
    portfolio_stage_incomplete: "组合阶段输入或适配器尚未满足合同",
    portfolio_build_blocked: "组合构建被输入完整性门禁阻断",
    source_incomplete: "候选来源标记为不完整",
    source_total_exceeds_requested: "来源总数大于本次请求代码数，可能存在截断",
    source_total_mismatch: "来源总数与候选请求分母不一致",
    source_total_missing: "来源没有提供明确总数",
    requested_records_missing: "部分请求候选没有对应研判记录",
    requested_codes_invalid: "候选请求中含有无效代码",
    conflicting_duplicate_records: "同一代码存在冲突研判记录",
    assessment_ref_missing: "候选缺少 assessment_ref 引用字段",
    score_missing_or_invalid: "候选缺少有效研判分数",
    assessment_not_ready: "候选研判状态未就绪",
    received_at_missing_or_invalid: "研判接收时点缺失、无时区或格式无效",
    received_at_future: "研判接收时点晚于快照截止时点",
    records_rejected: "存在不符合研判合同的候选记录",
    candidate_codes_mismatch: "候选代码与请求代码清单不一致",
    candidate_denominator_mismatch: "候选行数与请求分母不一致",
    candidate_binding_pair_incomplete: "候选快照 ID/hash 必须同时提交",
    candidate_snapshot_id_format_invalid: "候选快照 ID 格式无效",
    candidate_input_hash_format_invalid: "候选快照 input_hash 格式无效",
    candidate_binding_id_hash_disagree: "候选快照 ID 与 input_hash 不匹配",
    received_at_missing_or_invalid_groups_nonzero_or_invalid: "有候选缺少有效接收时点",
    snapshot_stage_incomplete: "候选、账户或价格快照阶段未完成",
    capture_not_ready: "输入快照尚未达到可构建状态",
    risk_or_capture_not_ready: "风险分析或输入快照尚未就绪",
    unrequested_records_present: "响应含有本次请求以外的候选记录",
    risk_adapter_not_provided: "风险分析适配器未接入",
    selection_adapter_not_provided: "候选选择适配器未接入",
    allocation_adapter_not_provided: "配置计算适配器未接入",
    forecast_adapter_not_provided: "预测适配器未接入",
    scenario_adapter_not_provided: "情景分析适配器未接入",
    account_reader_not_provided: "账户数据读取器未接入",
    candidate_reader_not_provided: "候选快照读取器未接入",
    price_reader_not_provided: "价格数据读取器未接入",
    retry_attempt_id_required: "此任务已失败；再次提交需要新的 retry_attempt_id",
    new_retry_attempt_id_required: "此重试标识已使用；请重新发起一次重试",
    retry_attempt_id_invalid: "重试标识格式无效",
    portfolio_job_tenant_identity_mismatch: "任务用户范围校验失败",
  });

  const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
  const fmt = (value, digits = 2) => {
    const number = Number(value);
    return value == null || value === "" || !Number.isFinite(number) ? "未知" : number.toFixed(digits);
  };
  const percent = (value) => value == null || !Number.isFinite(Number(value)) ? "未知" : `${fmt(Number(value) * 100)}%`;
  const ownValue = (record, keys) => {
    if (!record || typeof record !== "object") return undefined;
    const key = keys.find((name) => Object.prototype.hasOwnProperty.call(record, name));
    return key === undefined ? undefined : record[key];
  };

  function parseJsonText(value) {
    if (typeof value !== "string") return value;
    try { return JSON.parse(value); } catch (_) { return value; }
  }

  function reasonLabel(value) {
    const code = value && typeof value === "object"
      ? String(value.message || value.reason_code || value.code || value.reason || "")
      : String(value || "");
    if (REASON_LABELS[code]) return REASON_LABELS[code];
    if (/_adapter_not_provided$/.test(code)) return "所需分析适配器未接入";
    if (/_adapter_error$/.test(code)) return "所需分析适配器执行失败";
    return code || "接口未提供原因";
  }

  function querySaveBlockers(value) {
    const evidence = value?.candidate_evidence || value?.evidence || value || {};
    const groups = [value?.blocked_reasons, value?.blockers, value?.reason_codes, value?.diagnostics,
      evidence?.blocked_reasons, evidence?.blockers, evidence?.reason_codes, evidence?.diagnostics];
    return [...new Set(groups.flatMap((group) => Array.isArray(group) ? group : [])
      .map((reason) => reasonLabel(reason)).filter(Boolean))];
  }

  const PREVIEW_COUNT_LABELS = Object.freeze({
    requested_raw: "原始请求数",
    requested_unique: "去重后请求数",
    requested_invalid: "无效请求数",
    requested_duplicates: "重复请求数",
    records_raw: "原始候选记录行数",
    records_invalid_code: "代码无效的记录数",
    records_unrequested: "不在请求范围的记录数",
    records_duplicate_extra: "重复记录行数",
    records_conflicting_codes: "代码冲突数",
    records_conflicting_rows: "冲突记录行数",
    records_requested_code_groups: "请求代码分组数",
    records_rejected_groups: "拒绝分组数",
    records_rejected_rows: "拒绝记录行数",
    records_rejected: "拒绝数",
    missing: "缺失记录数",
    eligible: "合格记录数",
    excluded: "排除记录数",
    source_total: "来源总数",
    record_row_count: "读取到的记录行数",
    record_row_count_expected: "预期记录行数",
    result_row_count_expected: "预期结果行数",
  });

  function parseAwareTimestamp(value) {
    if (typeof value !== "string") return null;
    const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(\d{6})Z$/.exec(value.trim());
    if (!match) return null;
    const seconds = Date.parse(`${match[1]}Z`);
    if (!Number.isFinite(seconds) || new Date(seconds).toISOString().slice(0, 19) !== match[1]) return null;
    // C1 canonicalizes timestamps to UTC microseconds; compare the full value
    // so a sub-millisecond future receipt time cannot pass a millisecond check.
    return seconds * 1000 + Number(match[2]);
  }

  function codesSummary(codes) {
    const labels = [...new Set(codes)].slice(0, 5);
    const remaining = codes.length - labels.length;
    return `${labels.join("、") || "候选"}${remaining > 0 ? ` 等 ${remaining} 项` : ""}`;
  }

  function candidateSnapshotFrom(value) {
    if (!value || typeof value !== "object" || Array.isArray(value)) return null;
    if (value.schema_version === CANDIDATE_SCHEMA) return value;
    if (value.candidate_snapshot && typeof value.candidate_snapshot === "object") {
      return candidateSnapshotFrom(value.candidate_snapshot);
    }
    const captured = value.stages?.capture?.candidate_snapshot;
    return captured && typeof captured === "object" ? candidateSnapshotFrom(captured) : null;
  }

  function stableStringify(value, ancestors = new Set()) {
    if (!value || typeof value !== "object") {
      const encoded = JSON.stringify(value);
      return encoded === undefined ? "undefined" : encoded;
    }
    if (ancestors.has(value)) throw new TypeError("candidate_snapshot_circular");
    ancestors.add(value);
    const encoded = Array.isArray(value)
      ? `[${value.map((item) => stableStringify(item, ancestors)).join(",")}]`
      : `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${stableStringify(value[key], ancestors)}`).join(",")}}`;
    ancestors.delete(value);
    return encoded;
  }

  function frozenJsonCopy(value) {
    if (Array.isArray(value)) return Object.freeze(value.map(frozenJsonCopy));
    if (!value || typeof value !== "object") return value;
    return Object.freeze(Object.fromEntries(Object.entries(value).map(([key, item]) => [key, frozenJsonCopy(item)])));
  }

  function captureCandidateBinding(snapshot) {
    if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot)) return null;
    try {
      return Object.freeze({
        snapshot_id: snapshot.snapshot_id,
        input_hash: snapshot.input_hash,
        as_of: snapshot.as_of,
        source: snapshot.source && typeof snapshot.source === "object" ? frozenJsonCopy(snapshot.source) : null,
        content_fingerprint: stableStringify(snapshot),
      });
    } catch (_) {
      return null;
    }
  }

  function candidateSnapshotDriftIssue(binding, snapshot) {
    if (!binding || !snapshot || typeof snapshot !== "object") {
      return "当前候选预览已改变或不可用；原构建批次保持未确认。";
    }
    let fingerprint;
    try { fingerprint = stableStringify(snapshot); }
    catch (_) { return "候选预览内容无法稳定校验；已阻断旧批次结果，不可作为当前配比。"; }
    if (snapshot.snapshot_id !== binding.snapshot_id || snapshot.input_hash !== binding.input_hash
        || snapshot.as_of !== binding.as_of || fingerprint !== binding.content_fingerprint) {
      return "候选预览内容在请求期间发生变化；已阻断旧批次结果，不可作为当前配比。";
    }
    const source = snapshot.source;
    if (!source || !binding.source || source.source_id !== binding.source.source_id
        || source.source_kind !== binding.source.source_kind) {
      return "候选预览来源在请求期间发生变化；已阻断旧批次结果，不可作为当前配比。";
    }
    return "";
  }

  function candidateDenominator(snapshot) {
    const counts = snapshot?.counts;
    if (!counts || typeof counts !== "object") return "候选分母未知";
    const requested = Number.isInteger(counts.requested_unique) ? counts.requested_unique : "未知";
    const total = Number.isInteger(counts.source_total) ? counts.source_total : "未知";
    const eligible = Number.isInteger(counts.eligible) ? counts.eligible : "未知";
    const missing = Number.isInteger(counts.missing) ? counts.missing : "未知";
    const rejected = Number.isInteger(counts.records_rejected_groups) ? counts.records_rejected_groups : "未知";
    const source = snapshot.source && typeof snapshot.source === "object" ? snapshot.source : {};
    const raw = Number.isInteger(counts.requested_raw) ? counts.requested_raw : "未知";
    const duplicates = Number.isInteger(counts.requested_duplicates) ? counts.requested_duplicates : "未知";
    const denominatorAligned = Number.isInteger(requested) && Number.isInteger(total) && requested === total
      && Number.isInteger(eligible) && eligible === requested && counts.missing === 0
      && counts.records_rejected_groups === 0 && source.source_total === total;
    const screenComplete = source.source_kind === "screen" && source.complete === true
      && source.truncated === false && source.source_total_inferred === false
      && source.source_total_reported === total && denominatorAligned;
    const batchComplete = source.source_kind === "batch" && source.complete === true
      && source.truncated !== true && denominatorAligned;
    const coverage = screenComplete || batchComplete ? "完整性声明齐备" : "完整性未确认";
    return `来源 ${source.source_kind || "未知"} · source_total ${total} · 唯一请求 ${requested} / 原始请求 ${raw}（重复 ${duplicates}）· 合格 ${eligible} · 缺失 ${missing} · 拒绝组 ${rejected} · ${coverage}`;
  }

  function partialPortfolioFromJob(job) {
    const value = job?.result;
    if (!value || typeof value !== "object" || Array.isArray(value)) return null;
    if (value.portfolio && typeof value.portfolio === "object") return value.portfolio;
    if (value.result?.portfolio && typeof value.result.portfolio === "object") return value.result.portfolio;
    return value;
  }

  function candidateBindingIssue(expected, portfolio) {
    const returned = candidateSnapshotFrom(portfolio);
    if (!expected || typeof expected.snapshot_id !== "string" || typeof expected.input_hash !== "string") {
      return "当前预览没有可比较的候选快照身份；不能确认组合结果使用了同一批次。";
    }
    if (!returned || typeof returned.snapshot_id !== "string" || typeof returned.input_hash !== "string") {
      return "组合响应没有返回捕获的候选快照 ID/hash；不能确认结果与当前预览批次一致。";
    }
    if (returned.snapshot_id !== expected.snapshot_id || returned.input_hash !== expected.input_hash) {
      return "组合响应捕获的候选快照 ID/hash 与当前预览不一致；结果保持未确认。";
    }
    return "";
  }

  function candidateBindingError(message) {
    const error = new Error(message);
    error.candidateBindingIssue = message;
    return error;
  }

  function newRetryAttemptId() {
    const cryptoApi = global.crypto;
    if (cryptoApi && typeof cryptoApi.randomUUID === "function") return cryptoApi.randomUUID();
    return `c5-retry-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 14)}`;
  }

  function describeFailure(value, httpStatus) {
    const body = parseJsonText(value);
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      const text = typeof body === "string" && body.trim() ? body : "请求失败";
      return httpStatus ? `${text}（HTTP ${httpStatus}）` : text;
    }
    const details = [];
    if (Array.isArray(body.reason_codes) && body.reason_codes.length) {
      details.push(...body.reason_codes.map(reasonLabel));
    }
    if (Array.isArray(body.stage_errors)) {
      for (const item of body.stage_errors) {
        if (!item || typeof item !== "object") continue;
        const stage = typeof item.stage === "string" ? item.stage : "组合阶段";
        details.push(`${stage}：${reasonLabel(item.reason_code)}`);
      }
    }
    if (details.length) return [...new Set(details)].join("；");
    const message = body.message || (typeof body.error === "string" ? body.error : body.error?.message);
    if (!message && body.portfolio && typeof body.portfolio === "object") {
      return describeFailure(body.portfolio, httpStatus);
    }
    return message ? `${message}${httpStatus ? `（HTTP ${httpStatus}）` : ""}`
      : `接口未提供可识别的阻断原因${httpStatus ? `（HTTP ${httpStatus}）` : ""}`;
  }

  function snapshotBlockers(snapshot) {
    if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot)) {
      return ["未提供候选快照；需要不可变快照身份、完整性凭据和逐行研判记录。"];
    }
    const issues = [];
    if (snapshot.schema_version !== CANDIDATE_SCHEMA) issues.push("候选快照合同版本缺失或不匹配。");
    if (typeof snapshot.snapshot_id !== "string" || !snapshot.snapshot_id.trim()
        || typeof snapshot.input_hash !== "string" || !snapshot.input_hash.trim()) {
      issues.push("候选快照缺少 snapshot_id 或 input_hash。");
    } else if (!/^candidate-v1:[0-9a-f]{64}$/.test(snapshot.snapshot_id)
        || !/^[0-9a-f]{64}$/.test(snapshot.input_hash)
        || snapshot.snapshot_id !== `candidate-v1:${snapshot.input_hash}`) {
      issues.push("候选快照 ID/hash 格式无效或未配对；需要 candidate-v1:<64位小写十六进制> 与匹配的 64 位 input_hash。");
    }
    if (snapshot.status !== "ready") issues.push("候选快照状态不是 ready。");
    const cutoff = parseAwareTimestamp(snapshot.as_of);
    if (cutoff === null) issues.push("候选快照缺少可解析且带时区的截止时点 as_of。");
    const source = snapshot.source;
    if (!source || typeof source !== "object" || typeof source.source_id !== "string" || !source.source_id.trim()) {
      issues.push("候选快照缺少来源 source_id。");
    } else if (!new Set(["screen", "batch"]).has(source.source_kind)) {
      issues.push("候选来源类型不符合 C1 的 screen/batch 合同。");
    }
    if (source?.complete !== true || source?.truncated === true) issues.push("候选来源不完整或已截断。");
    const counts = snapshot.counts;
    const requested = counts?.requested_unique;
    const total = counts?.source_total;
    const eligible = counts?.eligible;
    const declaredSourceTotal = source?.source_total;
    if (!Number.isInteger(requested) || requested < 1 || !Number.isInteger(total) || total !== requested
        || !Number.isInteger(declaredSourceTotal) || declaredSourceTotal !== total
        || !Number.isInteger(eligible) || eligible !== requested) {
      issues.push("source_total、请求代码数和合格候选数不一致。");
    }
    for (const field of ["requested_invalid", "missing", "records_unrequested", "records_conflicting_codes",
      "records_rejected_groups", "records_invalid_code"]) {
      if (!Number.isInteger(counts?.[field]) || counts[field] !== 0) {
        issues.push(`候选快照计数 ${field} 非零或缺失，完整分母不能通过校验。`);
      }
    }
    if (source?.source_kind === "screen"
        && (source.truncated !== false || source.source_total_inferred !== false
          || !Number.isInteger(source.source_total_reported) || source.source_total_reported !== total)) {
      issues.push("筛选候选缺少明确的来源总数或未截断凭据。");
    }
    const candidates = snapshot.candidates;
    if (!Array.isArray(candidates) || !Number.isInteger(requested) || candidates.length !== requested) {
      issues.push("候选行数与请求分母不一致。");
    }
    const requestOutcomes = snapshot.request_outcomes;
    if (!Array.isArray(requestOutcomes) || requestOutcomes.some((row) => !row || row.status !== "requested" || typeof row.code !== "string")) {
      issues.push("请求代码清单不完整或含未通过校验的代码。");
    }
    if (Array.isArray(candidates)) {
      const seen = new Set();
      const missingAssessmentRef = [];
      const invalidScore = [];
      const notReady = [];
      const missingReceivedAt = [];
      const invalidReceivedAt = [];
      const futureReceivedAt = [];
      for (const row of candidates) {
        if (!row || typeof row !== "object" || typeof row.code !== "string" || !row.code.trim() || seen.has(row.code)) {
          issues.push("候选代码缺失或重复。");
        } else seen.add(row.code);
        const code = typeof row?.code === "string" && row.code.trim() ? row.code : "候选";
        if (typeof row?.assessment_ref !== "string" || !row.assessment_ref.trim()) missingAssessmentRef.push(code);
        if (row?.status !== "ready") notReady.push(code);
        if (typeof row?.score !== "number" || !Number.isFinite(row.score)) invalidScore.push(code);
        const receivedAt = row?.received_at;
        if (typeof receivedAt !== "string" || !receivedAt.trim()) missingReceivedAt.push(code);
        else {
          const received = parseAwareTimestamp(receivedAt);
          if (received === null) invalidReceivedAt.push(code);
          else if (cutoff !== null && received > cutoff) futureReceivedAt.push(code);
        }
      }
      if (missingAssessmentRef.length) issues.push(`${codesSummary(missingAssessmentRef)} 缺少 assessment_ref；页面不认证该引用的来源真实性。`);
      if (notReady.length) issues.push(`${codesSummary(notReady)} 的研判 status 不是 ready。`);
      if (invalidScore.length) issues.push(`${codesSummary(invalidScore)} 缺少有效研判 score；筛选机会分不能替代研判分。`);
      if (missingReceivedAt.length) issues.push(`${codesSummary(missingReceivedAt)} 缺少 received_at；每条 ready 研判都必须提供接收时点。`);
      if (invalidReceivedAt.length) issues.push(`${codesSummary(invalidReceivedAt)} 的 received_at 不可解析，或不符合 C1 的带时区 UTC 微秒格式。`);
      if (futureReceivedAt.length) issues.push(`${codesSummary(futureReceivedAt)} 的 received_at 晚于 as_of。`);
      if (Array.isArray(requestOutcomes) && requestOutcomes.every((row) => row && typeof row.code === "string")) {
        const requestedCodes = new Set(requestOutcomes.map((row) => row.code));
        if (requestedCodes.size !== seen.size || [...requestedCodes].some((code) => !seen.has(code))) {
          issues.push("候选代码与请求代码清单不一致。");
        }
      }
    }
    return [...new Set(issues)];
  }

  function buildPayloadBlockers(payload, snapshot) {
    const issues = [];
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) return ["组合请求参数未提供有效对象。"];
    const missing = BUILD_STRING_FIELDS.filter((field) => typeof payload[field] !== "string" || !payload[field].trim());
    const invalid = BUILD_OBJECT_FIELDS.filter((field) => !payload[field] || typeof payload[field] !== "object" || Array.isArray(payload[field]));
    if (missing.length) issues.push(`缺少服务要求的字符串字段：${missing.join("、")}。`);
    if (invalid.length) issues.push(`缺少服务要求的对象输入：${invalid.join("、")}。`);
    if (snapshot?.source?.source_id && payload.source_id !== snapshot.source.source_id) issues.push("请求 source_id 与当前候选快照来源不匹配。");
    if (snapshot?.source?.source_kind && payload.source_kind !== snapshot.source.source_kind) issues.push("请求 source_kind 与当前候选快照来源不匹配。");
    if (snapshot?.as_of && payload.as_of !== snapshot.as_of) issues.push("请求 as_of 与当前候选快照截止时点不匹配。");
    if (Object.prototype.hasOwnProperty.call(payload, "candidate_snapshot_id")
        && payload.candidate_snapshot_id !== snapshot?.snapshot_id) {
      issues.push("请求 candidate_snapshot_id 与当前预览候选快照不匹配。");
    }
    if (Object.prototype.hasOwnProperty.call(payload, "candidate_input_hash")
        && payload.candidate_input_hash !== snapshot?.input_hash) {
      issues.push("请求 candidate_input_hash 与当前预览候选快照不匹配。");
    }
    return issues;
  }

  async function requestJson(url, options, timeoutMs) {
    const parentSignal = options?.signal;
    const controller = new AbortController();
    const abortFromParent = () => controller.abort();
    if (parentSignal?.aborted) controller.abort();
    else parentSignal?.addEventListener("abort", abortFromParent, { once: true });
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      let token;
      try {
        const provider = global.LumoPortfolioAuth;
        if (!provider || typeof provider.getAccessToken !== "function") throw new Error("provider_missing");
        token = await provider.getAccessToken();
      } catch (_) {
        const error = new Error("登录/认证未接通");
        error.authUnavailable = true;
        throw error;
      }
      if (typeof token !== "string" || !/^[A-Za-z0-9_-]{54}$/.test(token)) {
        const error = new Error("登录/认证未接通");
        error.authUnavailable = true;
        throw error;
      }
      if (controller.signal.aborted) {
        const error = new Error("Aborted");
        error.name = "AbortError";
        throw error;
      }
      const headers = { ...(options?.headers || {}), Authorization: `Bearer ${token}` };
      const response = await fetch(url, { ...options, headers, signal: controller.signal });
      let body;
      try { body = await response.json(); }
      catch (_) { throw new Error(`接口返回了无法解析的 JSON（HTTP ${response.status}）`); }
      if (!response.ok) {
        const error = new Error(describeFailure(body, response.status));
        error.httpStatus = response.status;
        error.body = body;
        throw error;
      }
      return body;
    } catch (error) {
      if (error?.authUnavailable) throw error;
      if (error?.name === "AbortError" && !parentSignal?.aborted) throw new Error("请求超时，可重试或检查本地服务状态");
      throw error;
    } finally {
      clearTimeout(timer);
      parentSignal?.removeEventListener("abort", abortFromParent);
    }
  }

  function mount(container, hostOptions = {}) {
    if (!(container instanceof Element)) throw new TypeError("LumoPortfolio.mount requires a DOM element");
    const options = { ...DEFAULTS, ...hostOptions };
    const state = {
      epoch: 0,
      context: null,
      candidateSnapshot: null,
      contextKey: "",
      controller: null,
      busy: false,
      retryRequired: false,
      bindingIssue: "",
      resultBinding: null,
      status: "idle",
      message: "组合研究保持禁用，直到候选快照和服务要求的输入均可核验。",
      jobId: null,
      result: null,
      reviewBusy: false,
      historyItems: [],
      historyBusy: false,
      historyMessage: "尚未加载历史记录；不会自动选择最新记录。",
      historyEpoch: 0,
      historyController: null,
      selectedHistoryId: "",
      asOfDraft: "",
      previewBusy: false,
      previewEpoch: 0,
      previewController: null,
      previewDisplay: null,
      previewAuthorization: null,
    };

    const isCurrent = (epoch) => epoch === state.epoch;
    const jsonHeaders = { "Content-Type": "application/json" };
    function readinessBlockers() {
      const issues = snapshotBlockers(state.candidateSnapshot);
      if (typeof options.getBuildPayload !== "function") issues.push("组合参数提供器尚未接入，无法提供服务要求的完整输入。");
      if (options.requireExplicitQuerySavePreview) {
        const auth = state.previewAuthorization;
        if (state.previewDisplay && state.previewDisplay.c1_ready !== true) {
          issues.push("服务端未确认 c1_ready=true；当前随查随存记录仅供只读证据审查，禁止组合构建。");
          const reasons = querySaveBlockers(state.previewDisplay);
          if (reasons.length) issues.push(`服务端阻断原因：${reasons.join("；")}`);
        }
        if (!auth || auth.historyId !== state.selectedHistoryId || auth.asOf !== state.asOfDraft
            || auth.snapshotId !== state.candidateSnapshot?.snapshot_id
            || auth.inputHash !== state.candidateSnapshot?.input_hash) {
          issues.push("请先选择明确的随查随存 history ID，填写固定 as_of 并完成预览。未预览的快照不能提交构建。");
        }
      }
      if (state.bindingIssue) issues.push(state.bindingIssue);
      if (state.result && state.resultBinding) {
        const driftIssue = candidateSnapshotDriftIssue(state.resultBinding, state.candidateSnapshot);
        if (driftIssue) issues.push(driftIssue);
      }
      return [...new Set(issues)];
    }

    function render() {
      const result = state.result || {};
      const resultStages = result.stages && typeof result.stages === "object" ? result.stages : {};
      const capturedCandidate = resultStages.capture?.candidate_snapshot || null;
      const candidateSnapshot = state.candidateSnapshot || candidateSnapshotFrom(state.context);
      const previewDriftIssue = state.resultBinding
        ? candidateSnapshotDriftIssue(state.resultBinding, candidateSnapshot) : "";
      const returnedBindingIssue = state.result && state.resultBinding
        ? candidateBindingIssue(state.resultBinding, state.result) : "";
      const displayedBindingIssue = state.bindingIssue || previewDriftIssue || returnedBindingIssue;
      const resultCandidateCounts = result.counts?.candidate || capturedCandidate?.counts;
      const reasonCodes = Array.isArray(result.reason_codes) ? result.reason_codes : [];
      const stageErrors = Array.isArray(result.stage_errors) ? result.stage_errors : [];
      const stageRows = Object.entries(resultStages).filter(([, value]) => value && typeof value === "object");
      const resultIsReady = result.status === "ready" && state.status === "ready"
        && Boolean(state.resultBinding) && !displayedBindingIssue;
      const account = result.account && typeof result.account === "object" ? result.account : null;
      const actualPositions = Array.isArray(result.positions) ? result.positions : (Array.isArray(account?.positions) ? account.positions : null);
      const targetWeights = result.target_weights && typeof result.target_weights === "object" && !Array.isArray(result.target_weights) ? result.target_weights : null;
      const targetRows = targetWeights ? Object.entries(targetWeights) : [];
      const actualCash = result.cash ?? account?.cash;
      const exclusions = Array.isArray(result.selection_exclusions) ? result.selection_exclusions : [];
      const blockers = Array.isArray(result.blockers) ? result.blockers : [];
      const risks = result.risk_metrics || {};
      const displayStatus = displayedBindingIssue && state.result ? "partial" : state.status;
      const displayMessage = previewDriftIssue || state.message;
      const statusLabel = ({ idle: "待命", submitting: "提交中", running: "计算中", ready: "研究结果", partial: "部分结果／未完成", failed: "未完成", loading: "读取中" })[displayStatus] || displayStatus;
      const blockersNow = readinessBlockers();
      const actionDisabled = state.busy || state.reviewBusy || blockersNow.length > 0;
      const historyRows = state.historyItems.map((item) => {
        const pool = item?.portfolio_candidate_pool && typeof item.portfolio_candidate_pool === "object"
          ? item.portfolio_candidate_pool : (item?.candidate_pool && typeof item.candidate_pool === "object" ? item.candidate_pool : item || {});
        const historyId = String(item?.history_id || item?.id || pool.history_id || "");
        const requested = Array.isArray(pool.requested_codes) ? pool.requested_codes : [];
        const normalized = Array.isArray(pool.normalized_requested_codes) ? pool.normalized_requested_codes : [];
        const requestedRaw = Number.isInteger(item?.requested_raw_count) ? item.requested_raw_count
          : Number.isInteger(item?.requested_count) ? item.requested_count
            : Number.isInteger(pool.requested_raw_count) ? pool.requested_raw_count : (requested.length ? requested.length : null);
        const requestedUnique = Number.isInteger(item?.requested_unique_count) ? item.requested_unique_count
          : Number.isInteger(pool.requested_unique_count) ? pool.requested_unique_count : (normalized.length ? normalized.length : null);
        return {
          raw: item,
          historyId,
          jobId: String(item?.job_id || pool.job_id || ""),
          queryAt: String(item?.query_received_at || pool.query_received_at || "列表接口未提供"),
          savedAt: String(item?.saved_at || pool.saved_at || item?.created_at || "未知"),
          schema: String(item?.history_schema || item?.schema_version || pool.schema_version
            || (item?.candidate_pool_versioned === true ? "versioned" : "legacy / version envelope 缺失")),
          requestedRaw,
          requestedUnique,
          complete: item?.complete === true || pool.roster_complete === true,
          truncated: pool.stocks_truncated === true,
          selectionStatus: String(item?.selection_status || ""),
        };
      }).filter((item) => HISTORY_ID_PATTERN.test(item.historyId)
        && item.selectionStatus !== "blocked_duplicate_history_id");
      const selectedHistory = historyRows.find((item) => item.historyId === state.selectedHistoryId) || null;
      const historyOptions = historyRows.map((item) => `<option value="${escapeHtml(item.historyId)}" ${item.historyId === state.selectedHistoryId ? "selected" : ""}>${escapeHtml(item.historyId)} · 请求 ${escapeHtml(item.requestedRaw ?? "未知")} / 唯一 ${escapeHtml(item.requestedUnique ?? "未知")} · ${escapeHtml(item.savedAt)}</option>`).join("");
      const previewSource = state.previewDisplay || {};
      const previewEvidence = previewSource.candidate_evidence || previewSource.evidence || previewSource;
      const previewSnapshot = previewSource.candidate_snapshot || candidateSnapshotFrom(previewSource);
      const previewRoster = previewSource.roster || previewEvidence.roster || {};
      const previewCounts = previewSource.counts || previewSnapshot?.counts || previewEvidence.counts || {};
      const requestedCodes = Array.isArray(previewRoster.requested_codes) ? previewRoster.requested_codes
        : Array.isArray(previewEvidence.requested_codes) ? previewEvidence.requested_codes
          : Array.isArray(previewSource.requested_codes) ? previewSource.requested_codes : [];
      const normalizedCodes = Array.isArray(previewRoster.normalized_requested_codes) ? previewRoster.normalized_requested_codes
        : Array.isArray(previewEvidence.normalized_requested_codes) ? previewEvidence.normalized_requested_codes
          : Array.isArray(previewSnapshot?.request_outcomes) ? previewSnapshot.request_outcomes.map((row) => row?.code).filter((code) => typeof code === "string")
            : Array.isArray(previewEvidence.candidates) ? previewEvidence.candidates.map((row) => row?.code || row?.parser_normalized_code || row?.requested_code).filter((code) => typeof code === "string") : [];
      const uniqueCodes = normalizedCodes.length ? [...new Set(normalizedCodes.map((code) => String(code).trim()).filter(Boolean))]
        : [...new Set(requestedCodes.map((code) => String(code).trim()).filter(Boolean))];
      const previewCandidates = Array.isArray(previewSnapshot?.candidates) ? previewSnapshot.candidates
        : Array.isArray(previewEvidence.candidates) ? previewEvidence.candidates : [];
      const byCode = new Map();
      for (const row of previewCandidates) {
        if (!row || typeof row !== "object") continue;
        for (const code of [row.code, row.parser_normalized_code, row.requested_code]) {
          if (typeof code === "string" && code.trim()) {
            const key = code.trim();
            const rows = byCode.get(key) || [];
            rows.push(row);
            byCode.set(key, rows);
          }
        }
      }
      const perStockRows = uniqueCodes.map((code) => {
        const rows = byCode.get(code) || [];
        const row = rows[0] || null;
        const reasons = [...new Set(rows.flatMap((candidate) => Array.isArray(candidate?.reason_codes) ? candidate.reason_codes : []))];
        const statuses = rows.map((candidate) => candidate?.disposition || candidate?.status || candidate?.assessment_status).filter(Boolean);
        const disposition = statuses.find((status) => ["missing", "invalid", "duplicate", "unknown", "malformed"].includes(status))
          || statuses[0] || "missing";
        return `<tr><td>${escapeHtml(code)}</td><td>${escapeHtml(disposition)}</td><td>${reasons.length ? reasons.map((reason) => escapeHtml(reasonLabel(reason))).join("；") : "无缺失原因"}</td></tr>`;
      }).join("");
      const previewBlockReasons = querySaveBlockers(previewSource);
      const rawCount = Number.isInteger(previewCounts.requested_raw) ? previewCounts.requested_raw
        : Number.isInteger(previewRoster.requested_raw_count) ? previewRoster.requested_raw_count : requestedCodes.length;
      const uniqueCount = Number.isInteger(previewCounts.requested_unique) ? previewCounts.requested_unique
        : Number.isInteger(previewRoster.requested_unique_count) ? previewRoster.requested_unique_count : uniqueCodes.length;
      const eligibleCount = Number.isInteger(previewCounts.eligible) ? previewCounts.eligible
        : previewCandidates.filter((row) => row?.disposition === "evidence_present" || row?.status === "ready").length;
      const missingCount = Number.isInteger(previewCounts.missing) ? previewCounts.missing
        : uniqueCodes.filter((code) => !byCode.has(code)
          || byCode.get(code).some((row) => ["missing", "invalid", "unknown", "malformed"].includes(row?.disposition))).length;
      const denominatorCounts = {
        ...previewCounts,
        record_row_count: previewSource.record_row_count,
        record_row_count_expected: previewSource.record_row_count_expected,
        result_row_count_expected: previewSource.result_row_count_expected,
      };
      const denominatorRows = Object.entries(denominatorCounts).filter(([, value]) => Number.isInteger(value));
      const authUnavailable = !global.LumoPortfolioAuth || typeof global.LumoPortfolioAuth.getAccessToken !== "function";
      container.innerHTML = `
        <section class="portfolio-workbench" aria-live="polite">
          <header class="portfolio-workbench__header">
            <div><h2>组合研究</h2><p class="portfolio-workbench__status">${escapeHtml(statusLabel)} · ${escapeHtml(displayMessage)}</p></div>
            <button type="button" data-action="build" ${actionDisabled ? "disabled" : ""}>生成组合</button>
          </header>
          <section class="portfolio-workbench__query-save" aria-labelledby="portfolioQuerySaveTitle">
            <h3 id="portfolioQuerySaveTitle">随查随存候选池</h3>
            <p class="portfolio-workbench__note" role="note">模拟账户只读研究，不下单。研究评分仅作为原始研究证据，不是经过验证的策略信号。</p>
            <button type="button" data-action="load-query-save" ${state.historyBusy ? "disabled" : ""}>${state.historyBusy ? "加载中…" : "加载已保存记录"}</button>
            <label>历史记录（必须明确选择）
              <select data-role="query-save-history" aria-label="选择随查随存历史记录">
                <option value="">请选择一条历史记录；不会自动选择最新记录</option>${historyOptions}
              </select>
            </label>
            <label>固定截止时点 as_of（UTC，微秒）
              <input data-role="query-save-as-of" type="text" inputmode="text" autocomplete="off" spellcheck="false" placeholder="YYYY-MM-DDTHH:mm:ss.ffffffZ" value="${escapeHtml(state.asOfDraft)}" />
            </label>
            ${selectedHistory ? `<dl class="portfolio-workbench__history-meta">
              <dt>history ID</dt><dd>${escapeHtml(selectedHistory.historyId)}</dd>
              <dt>查询接收时间</dt><dd>${escapeHtml(selectedHistory.queryAt)}</dd>
              <dt>历史记录时间</dt><dd>${escapeHtml(selectedHistory.savedAt)}</dd>
              <dt>请求分母</dt><dd>原始 ${escapeHtml(selectedHistory.requestedRaw ?? "未知")} / 唯一 ${escapeHtml(selectedHistory.requestedUnique ?? "预览时显示")}</dd>
              <dt>roster/version</dt><dd>${escapeHtml(selectedHistory.schema)} · roster ${selectedHistory.complete ? "声明完整" : "未由列表接口确认完整"}${selectedHistory.truncated ? " · 已截断" : ""}</dd>
            </dl>` : ""}
            <button type="button" data-action="preview-query-save" ${state.previewBusy || !selectedHistory || !AS_OF_PATTERN.test(state.asOfDraft) ? "disabled" : ""}>${state.previewBusy ? "预览中…" : "预览所选历史记录"}</button>
            <p class="portfolio-workbench__query-save-status" role="status">${escapeHtml(state.historyMessage)}</p>
            ${authUnavailable ? `<p class="portfolio-workbench__blockers" role="alert">登录/认证未接通；需要内存认证接口 window.LumoPortfolioAuth.getAccessToken()。当前不会发送无头请求。</p>` : ""}
            ${state.previewDisplay ? `<section class="portfolio-workbench__query-save-preview" aria-label="所选候选池预览">
              <h4>预览证据</h4>
              <p>来源 ${escapeHtml(previewSource.source_id || "未知")} · 类型 ${escapeHtml(previewSource.source_kind || "未知")} · as_of ${escapeHtml(previewSource.as_of || "未知")}</p>
              <p>服务端 C1 状态：${previewSource.c1_ready === true ? "ready" : "blocked（c1_ready=false 或未提供）"}</p>
              <p>来源 complete：${previewSource.complete === true ? "true" : "false / 未确认"} · 状态：${escapeHtml(previewSource.status || "未提供")}</p>
              <p>候选分母：原始请求 ${escapeHtml(rawCount)} · 唯一请求 ${escapeHtml(uniqueCount)} · 有记录 ${escapeHtml(eligibleCount)} · 缺失 ${escapeHtml(missingCount)}</p>
              <p>候选快照：${escapeHtml(previewSnapshot?.snapshot_id || previewSource.candidate_snapshot_id || "未生成")} · input_hash ${escapeHtml(previewSnapshot?.input_hash || previewSource.candidate_input_hash || previewSource.input_hash || "未生成")}</p>
              ${denominatorRows.length ? `<dl class="portfolio-workbench__candidate-denominator">${denominatorRows.map(([key, value]) => `<dt>${escapeHtml(PREVIEW_COUNT_LABELS[key] || key)}</dt><dd>${escapeHtml(value)}</dd>`).join("")}</dl>` : ""}
              <p>每股状态只描述保存记录/证据完整性，不代表预测准确性或策略有效性。</p>
              ${perStockRows ? `<div class="portfolio-workbench__table-wrap"><table><thead><tr><th>代码</th><th>记录状态</th><th>原因</th></tr></thead><tbody>${perStockRows}</tbody></table></div>` : `<p>没有可显示的逐股记录；请求分母仍予保留。</p>`}
              ${previewBlockReasons.length ? `<h5>服务端阻断原因 / 预览诊断</h5><ul>${previewBlockReasons.map((reason) => `<li>${escapeHtml(reason)}</li>`).join("")}</ul>` : ""}
              ${previewSource.c1_ready !== true ? `<p class="portfolio-workbench__blockers" role="status">服务端未确认 C1 就绪；当前记录只用于只读证据审查，不能提交组合构建。</p>` : ""}
              ${previewSource.c1_ready === true && !state.previewAuthorization ? `<p class="portfolio-workbench__blockers" role="status">C1 就绪标记未与服务端候选快照 ID/input_hash 及快照内容完整配对；不能提交组合构建。</p>` : ""}
            </section>` : ""}
          </section>
          <p class="portfolio-workbench__note" role="note">候选来源、历史记录归属及哈希真实性由服务端在当前认证用户范围内重新读取和核验；浏览器显示不能替代服务端校验。</p>
          <p class="portfolio-workbench__candidate-batch">候选批次：${escapeHtml(candidateDenominator(candidateSnapshot))}</p>
          ${blockersNow.length ? `<div class="portfolio-workbench__blockers" role="status"><strong>暂不可构建</strong><ul>${blockersNow.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul></div>` : ""}
          ${state.jobId ? `<p class="portfolio-workbench__job">任务：${escapeHtml(state.jobId)}</p>` : ""}
          ${state.result ? `
            <div class="portfolio-workbench__meta">
              <span>组合 ${escapeHtml(result.portfolio_id || "—")}</span>
              <span>截止 ${escapeHtml(result.as_of || "—")}</span>
              <span>期限 ${escapeHtml(result.horizon ?? "—")}</span>
              <span>状态 ${escapeHtml(result.validation_status || result.status || "—")}</span>
            </div>
            <p class="portfolio-workbench__candidate-denominator">执行捕获候选分母：${escapeHtml(candidateDenominator({ source: capturedCandidate?.source, counts: resultCandidateCounts }))}</p>
            ${reasonCodes.length ? `<section><h3>组合阻断原因</h3><ul>${reasonCodes.map((code) => `<li>${escapeHtml(reasonLabel(code))}</li>`).join("")}</ul></section>` : ""}
            ${stageErrors.length ? `<section><h3>阶段错误</h3><ul>${stageErrors.map((item) => `<li>${escapeHtml(item.stage || "组合阶段")}：${escapeHtml(reasonLabel(item.reason_code))}${item.error_class ? `（${escapeHtml(item.error_class)}）` : ""}</li>`).join("")}</ul></section>` : ""}
            ${stageRows.length ? `<section><h3>阶段状态</h3><ul>${stageRows.map(([name, stage]) => `<li>${escapeHtml(name)}：${escapeHtml(stage.status || "未知")}${Array.isArray(stage.reason_codes) && stage.reason_codes.length ? ` · ${stage.reason_codes.map(reasonLabel).map(escapeHtml).join("、")}` : ""}</li>`).join("")}</ul></section>` : ""}
            ${displayedBindingIssue ? `<p class="portfolio-workbench__partial-notice" role="status">${escapeHtml(displayedBindingIssue)}</p>` : ""}
            ${!resultIsReady ? `<p class="portfolio-workbench__partial-notice" role="status">当前响应为部分结果或未完成状态；不会将其显示为有效组合方案。</p>` : ""}
            ${resultIsReady ? `
            <div class="portfolio-workbench__metrics">
              <div><span>目标现金比例</span><b>${percent(result.cash_weight)}</b></div>
              <div><span>账户现金（存量）</span><b>${escapeHtml(actualCash == null ? "未知" : (typeof actualCash === "object" ? `${fmt(ownValue(actualCash, ["cash_balance", "balance", "value", "amount"]))}${ownValue(actualCash, ["currency"]) ? ` ${escapeHtml(ownValue(actualCash, ["currency"]))}` : ""}` : fmt(actualCash)))}</b></div>
              <div><span>集中度</span><b>${fmt(risks.concentration ?? risks.concentration_ratio)}</b></div>
              <div><span>风险贡献</span><b>${escapeHtml(risks.contribution_summary || "未知")}</b></div>
            </div>
            <h3>目标配置（研究方案）</h3>
            ${targetRows.length ? `<div class="portfolio-workbench__table-wrap"><table><thead><tr><th>股票</th><th>目标权重</th></tr></thead><tbody>${targetRows.map(([code, weight]) => `<tr><td>${escapeHtml(code)}</td><td>${percent(weight)}</td></tr>`).join("")}</tbody></table></div>` : "<p>目标权重：未知</p>"}
            <h3>已有账户持仓（观测存量）</h3>
            ${actualPositions ? (actualPositions.length ? `<div class="portfolio-workbench__table-wrap"><table><thead><tr><th>股票</th><th>已有数量</th><th>已有市值</th></tr></thead><tbody>${actualPositions.map((item) => `<tr><td>${escapeHtml(item.name || item.code || item.security_code || "未知")}</td><td>${fmt(ownValue(item, ["quantity", "shares", "qty"]), 0)}</td><td>${fmt(ownValue(item, ["market_value", "value"]))}</td></tr>`).join("")}</tbody></table></div>` : "<p>已有账户持仓：空</p>") : "<p>已有账户持仓：未知</p>"}
            <h3>未入选原因</h3>
            ${exclusions.length ? `<ul>${exclusions.map((item) => `<li>${escapeHtml(item.name || item.code || item.security_code || "候选")}：${escapeHtml(item.reason || item.reason_code || "未说明")}</li>`).join("")}</ul>` : "<p>无排除项或接口未返回排除明细。</p>"}
            <h3>情景与未建模项</h3>
            <pre>${escapeHtml(JSON.stringify({ scenarios: result.scenario_assumptions ?? result.scenarios ?? [], not_modeled: result.not_modeled ?? [] }, null, 2))}</pre>
            ` : ""}
            ${blockers.length ? `<h3>阻断原因</h3><ul>${blockers.map((item) => `<li>${escapeHtml(typeof item === "string" ? item : item.message || item.code || JSON.stringify(item))}</li>`).join("")}</ul>` : ""}
            <p class="portfolio-workbench__disclaimer">${escapeHtml(result.effect_status || "not_confirmed")} · ${escapeHtml(result.external_gate || "pending")} · 研究参考，不构成买卖建议/指令</p>
            ${resultIsReady && options.getReviewPayload ? `<button type="button" data-action="review" ${state.busy || state.reviewBusy ? "disabled" : ""}>追加复盘</button>` : ""}
          ` : ""}
          ${["failed", "partial"].includes(state.status) && state.retryRequired ? `<button type="button" data-action="retry" ${actionDisabled ? "disabled" : ""}>重新提交</button>` : ""}
        </section>`;
    }

    function applyContext(context, previewAuthorization = null, previewDisplay = null) {
      state.epoch += 1;
      state.controller?.abort();
      state.controller = null;
      state.context = context || null;
      state.candidateSnapshot = candidateSnapshotFrom(context);
      state.previewAuthorization = previewAuthorization;
      state.previewDisplay = previewDisplay;
      state.contextKey = String(state.candidateSnapshot?.snapshot_id || context?.identity || context?.candidate_snapshot_id || context?.snapshot_id || "");
      state.busy = false;
      state.reviewBusy = false;
      state.retryRequired = false;
      state.bindingIssue = "";
      state.resultBinding = null;
      state.status = "idle";
      state.message = context ? "候选上下文已切换；旧任务响应将被忽略。" : "组合研究保持禁用，直到候选快照和服务要求的输入均可核验。";
      state.jobId = null;
      state.result = null;
      render();
      return state.epoch;
    }

    function setContext(context) {
      return applyContext(context, null, null);
    }

    function invalidatePreview(message) {
      state.previewEpoch += 1;
      state.previewController?.abort();
      state.previewController = null;
      state.previewBusy = false;
      state.previewAuthorization = null;
      state.previewDisplay = null;
      applyContext(null, null, null);
      state.historyMessage = message;
      render();
    }

    async function loadQuerySaveHistory() {
      const epoch = ++state.historyEpoch;
      state.historyController?.abort();
      invalidatePreview("历史列表正在刷新；旧预览与构建上下文已作废。刷新后仍需明确选择并重新预览。");
      const controller = new AbortController();
      state.historyController = controller;
      state.historyBusy = true;
      state.historyMessage = "正在读取当前认证用户的随查随存历史记录…";
      render();
      try {
        const response = await requestJson(options.historyListUrl, { signal: controller.signal }, options.timeoutMs);
        if (epoch !== state.historyEpoch || controller.signal.aborted) return null;
        const items = Array.isArray(response?.items) ? response.items : null;
        if (response?.success === false || !items) throw new Error("历史记录列表响应格式无效");
        state.historyItems = items.filter((item) => {
          const pool = item?.portfolio_candidate_pool && typeof item.portfolio_candidate_pool === "object"
            ? item.portfolio_candidate_pool : (item?.candidate_pool && typeof item.candidate_pool === "object" ? item.candidate_pool : item || {});
          return HISTORY_ID_PATTERN.test(String(item?.history_id || item?.id || pool.history_id || ""));
        });
        if (!state.historyItems.some((item) => {
          const pool = item?.portfolio_candidate_pool && typeof item.portfolio_candidate_pool === "object"
            ? item.portfolio_candidate_pool : (item?.candidate_pool && typeof item.candidate_pool === "object" ? item.candidate_pool : item || {});
          return String(item?.history_id || item?.id || pool.history_id || "") === state.selectedHistoryId;
        })) {
          state.selectedHistoryId = "";
          invalidatePreview("历史记录已更新；请明确重新选择一条记录并重新预览。没有自动选择最新项。");
        }
        state.historyMessage = state.historyItems.length
          ? `已加载 ${state.historyItems.length} 条记录；请选择明确的 history ID，再填写固定 as_of 并预览。`
          : "没有可选历史记录；未选择任何默认记录。";
        return state.historyItems;
      } catch (error) {
        if (epoch !== state.historyEpoch || controller.signal.aborted) return null;
        state.historyMessage = error?.authUnavailable ? "登录/认证未接通" : (error?.message || "读取历史记录失败");
        return null;
      } finally {
        if (epoch === state.historyEpoch) {
          state.historyBusy = false;
          if (state.historyController === controller) state.historyController = null;
          render();
        }
      }
    }

    async function previewQuerySaveHistory() {
      const historyId = state.selectedHistoryId;
      const asOf = state.asOfDraft;
      if (!HISTORY_ID_PATTERN.test(historyId)) {
        state.historyMessage = "请先明确选择一条有效 history ID。";
        render();
        return null;
      }
      if (!AS_OF_PATTERN.test(asOf) || parseAwareTimestamp(asOf) === null) {
        state.historyMessage = "请填写固定的 UTC 微秒时点，例如 2026-10-30T07:00:00.000000Z。";
        render();
        return null;
      }

      const epoch = ++state.previewEpoch;
      state.previewController?.abort();
      const controller = new AbortController();
      state.previewController = controller;
      state.previewBusy = true;
      state.previewAuthorization = null;
      state.previewDisplay = null;
      applyContext(null, null, null);
      state.historyMessage = "正在预览所选 history ID 与固定 as_of…";
      render();
      try {
        const response = await requestJson(options.historyPreviewUrl(historyId, asOf), { signal: controller.signal }, options.timeoutMs);
        if (epoch !== state.previewEpoch || controller.signal.aborted
            || historyId !== state.selectedHistoryId || asOf !== state.asOfDraft) return null;
        if (response?.success === false) throw new Error(describeFailure(response));
        const expectedSourceId = `query-save:${historyId}`;
        if (response?.source_id !== expectedSourceId || response?.source_kind !== "batch" || response?.as_of !== asOf) {
          throw new Error("预览响应未绑定到当前选择的 history ID、batch 来源和固定 as_of；已阻断快照绑定。");
        }

        const snapshot = response.candidate_snapshot && typeof response.candidate_snapshot === "object"
          ? response.candidate_snapshot : null;
        const snapshotId = response.candidate_snapshot_id;
        const inputHash = response.candidate_input_hash || response.input_hash;
        let authorization = null;
        let context = null;
        if (response?.c1_ready === true && snapshot && typeof snapshotId === "string" && typeof inputHash === "string"
            && snapshotId === snapshot.snapshot_id && inputHash === snapshot.input_hash
            && snapshot.source?.source_id === expectedSourceId && snapshot.source?.source_kind === "batch"
            && snapshot.as_of === asOf && /^candidate-v1:[0-9a-f]{64}$/.test(snapshotId)
            && /^[0-9a-f]{64}$/.test(inputHash) && snapshotId === `candidate-v1:${inputHash}`) {
          authorization = Object.freeze({
            historyId,
            sourceId: expectedSourceId,
            sourceKind: "batch",
            asOf,
            snapshotId,
            inputHash,
            contentFingerprint: stableStringify(snapshot),
          });
          context = {
            history_id: historyId,
            source_id: expectedSourceId,
            source_kind: "batch",
            as_of: asOf,
            candidate_snapshot: snapshot,
          };
        }
        state.historyMessage = authorization
          ? "预览已绑定到明确 history ID 与固定 as_of；完整性门禁仍须全部通过才能构建。"
          : response?.c1_ready !== true
            ? "服务端未确认 c1_ready=true；已展示完整请求分母与阻断诊断，不能构建。"
            : "已显示预览证据，但服务端 candidate snapshot ID/hash 与快照内容未完整配对；不能构建。";
        applyContext(context, authorization, response);
        return response;
      } catch (error) {
        if (epoch !== state.previewEpoch || controller.signal.aborted) return null;
        state.historyMessage = error?.authUnavailable ? "登录/认证未接通" : (error?.message || "候选预览失败");
        return null;
      } finally {
        if (epoch === state.previewEpoch) {
          state.previewBusy = false;
          if (state.previewController === controller) state.previewController = null;
          render();
        }
      }
    }

    function portfolioJobStatusUrl(response) {
      const topLevelId = response?.job_id;
      const nestedId = response?.job?.id;
      if ((topLevelId != null && (typeof topLevelId !== "string" || !topLevelId))
          || (nestedId != null && (typeof nestedId !== "string" || !nestedId))
          || (topLevelId != null && nestedId != null && topLevelId !== nestedId)) {
        throw new Error("build 响应中的 job_id 不一致或无效");
      }
      const jobId = topLevelId ?? nestedId;
      if (typeof jobId !== "string" || !jobId) throw new Error("build 响应缺少有效 job_id");
      const expectedPath = `/api/portfolio/jobs/${encodeURIComponent(jobId)}`;
      if (typeof response.status_url !== "string" || response.status_url !== expectedPath) {
        throw new Error("build 响应的 status_url 不是与 job_id 匹配的本地组合任务路径");
      }
      return { jobId, statusUrl: expectedPath };
    }

    async function pollJob(jobId, statusUrl, epoch, signal, binding, candidateSnapshot, buildContext) {
      for (let attempt = 0; attempt < options.maxPollAttempts; attempt += 1) {
        if (!isCurrent(epoch)) return null;
        const response = await requestJson(statusUrl, { signal }, options.timeoutMs);
        if (!isCurrent(epoch)) return null;
        const driftIssue = candidateSnapshotDriftIssue(binding, candidateSnapshot);
        if (driftIssue) throw candidateBindingError(driftIssue);
        if (state.candidateSnapshot !== candidateSnapshot || state.context !== buildContext) return null;
        if (response?.success === false) throw new Error(describeFailure(response));
        const job = response?.job;
        if (!job || typeof job !== "object" || Array.isArray(job)) {
          throw new Error("任务状态响应缺少 job 对象");
        }
        if (typeof job.id !== "string" || !job.id || job.id !== jobId) {
          throw new Error("任务状态响应缺少匹配的 job_id");
        }
        if (!isCurrent(epoch)) return null;
        const failed = ["failed", "cancelled"].includes(job.status);
        state.status = failed ? (partialPortfolioFromJob(job) ? "partial" : "failed") : "running";
        state.message = failed
          ? describeFailure(job.error || job.result || "组合任务失败")
          : (job.progress_message || job.message || "后台任务处理中");
        render();
        if (["finished", "completed", "succeeded"].includes(job.status)) return job;
        if (failed) return { ...job, terminal_failure: true };
        await new Promise((resolve) => setTimeout(resolve, options.pollIntervalMs));
      }
      throw new Error("等待组合任务超时；可重试查询或重新提交");
    }

    async function build() {
      if (state.busy || state.reviewBusy) return;
      const currentBlockers = readinessBlockers();
      if (currentBlockers.length) {
        state.status = "idle";
        state.message = "候选快照或必要输入不完整；未提交组合请求。";
        render();
        return;
      }
      const epoch = state.epoch;
      const candidateSnapshot = state.candidateSnapshot;
      const buildContext = state.context;
      const candidateBinding = captureCandidateBinding(candidateSnapshot);
      if (!candidateBinding) {
        state.status = "idle";
        state.message = "候选快照无法固定身份和内容指纹；未提交组合请求。";
        render();
        return;
      }
      const controller = new AbortController();
      state.controller?.abort();
      state.controller = controller;
      state.busy = true;
      state.status = "submitting";
      state.message = "正在提交显式组合请求…";
      state.jobId = null;
      state.result = null;
      state.bindingIssue = "";
      state.resultBinding = candidateBinding;
      const retryRequired = state.retryRequired;
      state.retryRequired = false;
      render();
      try {
        if (typeof options.getBuildPayload !== "function") throw new Error("尚未接入组合请求参数提供器");
        const payload = await options.getBuildPayload(buildContext);
        if (!isCurrent(epoch)) return;
        const preSubmitDrift = candidateSnapshotDriftIssue(candidateBinding, candidateSnapshot);
        if (preSubmitDrift) throw candidateBindingError(preSubmitDrift);
        if (state.candidateSnapshot !== candidateSnapshot || state.context !== buildContext) return;
        const explicitPreview = state.previewAuthorization;
        if (options.requireExplicitQuerySavePreview) {
          const selectedNow = container.querySelector('[data-role="query-save-history"]')?.value || "";
          const asOfNow = container.querySelector('[data-role="query-save-as-of"]')?.value || "";
          if (!explicitPreview || selectedNow !== explicitPreview.historyId || state.selectedHistoryId !== explicitPreview.historyId
              || asOfNow !== explicitPreview.asOf || state.asOfDraft !== explicitPreview.asOf
              || explicitPreview.snapshotId !== candidateBinding.snapshot_id
              || explicitPreview.inputHash !== candidateBinding.input_hash
              || explicitPreview.contentFingerprint !== candidateBinding.content_fingerprint) {
            throw new Error("history ID、固定 as_of 或预览候选快照已变化；请重新预览后再构建。");
          }
        }
        const payloadBlockers = buildPayloadBlockers(payload, candidateBinding);
        if (payloadBlockers.length) throw new Error(`${payloadBlockers.join("；")} 尚未提交组合请求。`);
        const requestPayload = {
          ...payload,
          ...(explicitPreview ? {
            history_id: explicitPreview.historyId,
            source_id: explicitPreview.sourceId,
            source_kind: explicitPreview.sourceKind,
            as_of: explicitPreview.asOf,
          } : {}),
          candidate_snapshot_id: candidateBinding.snapshot_id,
          candidate_input_hash: candidateBinding.input_hash,
          ...(retryRequired ? { retry_attempt_id: newRetryAttemptId() } : {}),
        };
        const submitted = await requestJson(options.buildUrl, {
          method: "POST", headers: jsonHeaders, body: JSON.stringify(requestPayload), signal: controller.signal,
        }, options.timeoutMs);
        if (!isCurrent(epoch)) return;
        const submitDrift = candidateSnapshotDriftIssue(candidateBinding, candidateSnapshot);
        if (submitDrift) throw candidateBindingError(submitDrift);
        if (state.candidateSnapshot !== candidateSnapshot || state.context !== buildContext) return;
        const { jobId, statusUrl } = portfolioJobStatusUrl(submitted);
        state.retryRequired = false;
        state.jobId = jobId;
        state.status = "running";
        state.message = "组合任务已提交，正在等待结果…";
        render();
        const job = await pollJob(jobId, statusUrl, epoch, controller.signal, candidateBinding, candidateSnapshot, buildContext);
        if (!isCurrent(epoch)) return;
        const pollDrift = candidateSnapshotDriftIssue(candidateBinding, candidateSnapshot);
        if (pollDrift) throw candidateBindingError(pollDrift);
        if (job?.terminal_failure) {
          state.result = partialPortfolioFromJob(job);
          state.bindingIssue = state.result ? candidateBindingIssue(candidateBinding, state.result) : "";
          state.resultBinding = candidateBinding;
          state.status = state.result ? "partial" : "failed";
          state.retryRequired = true;
          state.message = describeFailure(job.error || state.result || "组合任务未完成");
          return;
        }
        const portfolioId = job?.portfolio_id || job?.result?.portfolio_id || job?.result?.portfolio?.portfolio_id;
        if (!portfolioId) throw new Error("任务完成，但未返回 portfolio_id");
        state.status = "loading";
        state.message = "任务完成，正在读取不可变组合结果…";
        render();
        const detail = await requestJson(options.portfolioUrl(portfolioId), { signal: controller.signal }, options.timeoutMs);
        if (!isCurrent(epoch)) return;
        const detailDrift = candidateSnapshotDriftIssue(candidateBinding, candidateSnapshot);
        if (detailDrift) throw candidateBindingError(detailDrift);
        if (state.candidateSnapshot !== candidateSnapshot || state.context !== buildContext) return;
        state.result = detail.portfolio || detail;
        state.resultBinding = candidateBinding;
        if (detail?.success === false) {
          state.status = state.result ? "partial" : "failed";
          state.message = describeFailure(detail);
        } else {
          state.bindingIssue = candidateBindingIssue(candidateBinding, state.result);
          state.status = state.bindingIssue || state.result?.status !== "ready" ? "partial" : "ready";
          state.message = state.bindingIssue || (state.status === "ready"
            ? "结果候选 ID/hash 与当前批次一致；来源真实性仍由服务端负责。"
            : describeFailure(state.result));
        }
      } catch (error) {
        if (!isCurrent(epoch)) return;
        if (error?.candidateBindingIssue) state.bindingIssue = error.candidateBindingIssue;
        state.jobId = typeof error?.body?.job_id === "string" ? error.body.job_id : state.jobId;
        const errorPortfolio = error?.body?.portfolio;
        if (errorPortfolio && typeof errorPortfolio === "object") {
          state.result = errorPortfolio;
          state.resultBinding = candidateBinding;
          state.bindingIssue = state.bindingIssue || candidateBindingIssue(candidateBinding, state.result);
          state.status = "partial";
          state.message = describeFailure(errorPortfolio, error.httpStatus);
        } else {
          state.status = "failed";
          state.message = error?.message || String(error);
        }
        const reasons = error?.body?.reason_codes;
        if (error?.body?.retry_field === "retry_attempt_id"
            || (Array.isArray(reasons) && reasons.some((code) => ["retry_attempt_id_required", "new_retry_attempt_id_required"].includes(code)))) {
          state.retryRequired = true;
        }
      } finally {
        if (isCurrent(epoch)) {
          state.busy = false;
          if (state.controller === controller) state.controller = null;
          render();
        }
      }
    }

    async function appendReview() {
      const previewDrift = state.resultBinding
        ? candidateSnapshotDriftIssue(state.resultBinding, state.candidateSnapshot) : "缺少固定候选批次绑定，不能追加复盘。";
      const resultBindingIssue = state.resultBinding ? candidateBindingIssue(state.resultBinding, state.result) : previewDrift;
      if (previewDrift || resultBindingIssue) {
        state.bindingIssue = previewDrift || resultBindingIssue;
        state.status = "partial";
        state.message = state.bindingIssue;
        render();
        return;
      }
      if (!state.result?.portfolio_id || state.status !== "ready"
          || typeof options.getReviewPayload !== "function" || state.reviewBusy || state.busy) return;
      const epoch = state.epoch;
      const candidateSnapshot = state.candidateSnapshot;
      const buildContext = state.context;
      const candidateBinding = state.resultBinding;
      const controller = new AbortController();
      state.controller?.abort();
      state.controller = controller;
      state.reviewBusy = true;
      render();
      try {
        const payload = await options.getReviewPayload(state.result);
        if (!isCurrent(epoch)) return;
        const driftIssue = candidateSnapshotDriftIssue(candidateBinding, candidateSnapshot);
        if (driftIssue) throw candidateBindingError(driftIssue);
        if (state.candidateSnapshot !== candidateSnapshot || state.context !== buildContext) return;
        const review = await requestJson(options.reviewUrl(state.result.portfolio_id), {
          method: "POST", headers: jsonHeaders, body: JSON.stringify(payload), signal: controller.signal,
        }, options.timeoutMs);
        if (!isCurrent(epoch)) return;
        const responseDrift = candidateSnapshotDriftIssue(candidateBinding, candidateSnapshot);
        if (responseDrift) throw candidateBindingError(responseDrift);
        state.message = review.message || "复盘证据已追加；原组合记录保持不变。";
      } catch (error) {
        if (isCurrent(epoch)) {
          if (error?.candidateBindingIssue) {
            state.bindingIssue = error.candidateBindingIssue;
            state.status = "partial";
          }
          state.message = `复盘未完成：${describeFailure(error?.message || error)}`;
        }
      } finally {
        if (isCurrent(epoch)) {
          state.reviewBusy = false;
          if (state.controller === controller) state.controller = null;
          render();
        }
      }
    }

    container.addEventListener("click", (event) => {
      const action = event.target.closest("[data-action]")?.dataset.action;
      if (action === "build" || action === "retry") build();
      if (action === "review") appendReview();
      if (action === "load-query-save") loadQuerySaveHistory();
      if (action === "preview-query-save") previewQuerySaveHistory();
    });
    container.addEventListener("change", (event) => {
      const role = event.target?.dataset?.role;
      if (role === "query-save-history") {
        const nextId = String(event.target.value || "");
        if (nextId === state.selectedHistoryId) return;
        state.selectedHistoryId = nextId;
        invalidatePreview(nextId
          ? "已明确选择 history ID；请填写固定 as_of 并显式预览。旧预览和任务已作废。"
          : "尚未选择 history ID；不会自动选择最新记录。旧预览和任务已作废。");
      } else if (role === "query-save-as-of") {
        const nextAsOf = String(event.target.value || "").trim();
        if (nextAsOf === state.asOfDraft) return;
        state.asOfDraft = nextAsOf;
        invalidatePreview("固定 as_of 已变化；旧候选预览和任务已作废，请重新预览。");
      }
    });
    render();
    return Object.freeze({
      setContext,
      loadQuerySaveHistory,
      previewQuerySaveHistory,
      build,
      refresh: async () => {
        const id = state.result?.portfolio_id;
        if (!id || state.busy || state.reviewBusy) return null;
        const epoch = state.epoch;
        const candidateSnapshot = state.candidateSnapshot;
        const buildContext = state.context;
        const candidateBinding = state.resultBinding || captureCandidateBinding(candidateSnapshot);
        const preRefreshDrift = candidateSnapshotDriftIssue(candidateBinding, candidateSnapshot);
        if (preRefreshDrift) {
          state.bindingIssue = preRefreshDrift;
          state.status = "partial";
          state.message = preRefreshDrift;
          render();
          return null;
        }
        state.controller?.abort();
        const controller = new AbortController();
        state.controller = controller;
        state.resultBinding = candidateBinding;
        state.busy = true;
        state.status = "loading";
        state.message = "正在刷新当前组合…";
        render();
        try {
          const result = await requestJson(options.portfolioUrl(id), { signal: controller.signal }, options.timeoutMs);
          if (!isCurrent(epoch)) return null;
          const driftIssue = candidateSnapshotDriftIssue(candidateBinding, candidateSnapshot);
          if (driftIssue) throw candidateBindingError(driftIssue);
          if (state.candidateSnapshot !== candidateSnapshot || state.context !== buildContext) return null;
          state.result = result.portfolio || result;
          state.bindingIssue = candidateBindingIssue(candidateBinding, state.result);
          state.status = state.bindingIssue || state.result?.status !== "ready" ? "partial" : "ready";
          state.message = state.bindingIssue || (state.status === "ready" ? "结果已刷新。" : describeFailure(state.result));
          return state.result;
        } catch (error) {
          if (isCurrent(epoch)) {
            if (error?.candidateBindingIssue) state.bindingIssue = error.candidateBindingIssue;
            const errorPortfolio = error?.body?.portfolio;
            if (errorPortfolio && typeof errorPortfolio === "object") {
              state.result = errorPortfolio;
              state.resultBinding = candidateBinding;
              state.bindingIssue = state.bindingIssue || candidateBindingIssue(candidateBinding, state.result);
              state.status = "partial";
              state.message = describeFailure(errorPortfolio, error.httpStatus);
            } else {
              state.status = "failed";
              state.message = error?.message || String(error);
            }
          }
          return null;
        } finally {
          if (isCurrent(epoch)) { state.busy = false; state.controller = null; render(); }
        }
      },
      destroy: () => {
        state.epoch += 1;
        state.historyEpoch += 1;
        state.previewEpoch += 1;
        state.controller?.abort();
        state.historyController?.abort();
        state.previewController?.abort();
        container.replaceChildren();
      },
    });
  }

  global.LumoPortfolio = Object.freeze({ mount });
})(window);
