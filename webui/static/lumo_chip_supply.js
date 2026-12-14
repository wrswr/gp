(() => {
  "use strict";

  const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);

  const numberText = (value, digits = 2, suffix = "") => {
    const number = Number(value);
    return Number.isFinite(number) ? `${number.toFixed(digits)}${suffix}` : "—";
  };

  const sourceText = (source) => ({
    eastmoney_stock_cyq_em: "东财筹码分布",
    tushare_cyq_perf: "Tushare cyq_perf",
    local_qfq_ohlcv: "本地前复权成交价量估算",
    unknown: "来源未记录",
  })[source] || source || "来源未知";

  function renderChipSupply(payload, hostId) {
    const host = document.getElementById(hostId);
    if (!host) return;
    host.querySelector("#chipSupplyPressureCard")?.remove();

    const data = payload?.supply_pressure || payload?.chip_control?.supply_pressure;
    if (!data) return;

    const stateText = ({
      ready: "供应商数据 · 日期一致 · 估算参考",
      derived_estimate: "本地前复权成交价量估算 · 非真实持仓数据",
      stale: "旧缓存 · 不生成判断",
      date_mismatch: "日期未对齐 · 不生成判断",
      date_unknown: "日期缺失 · 不生成判断",
      provenance_incomplete: "来源/接收时间缺失 · 不生成判断",
      unconfirmed: "数据状态未确认 · 不生成判断",
      incomplete: "数据不完整 · 不生成判断",
      unavailable: "筹码数据不可用",
    })[data.signal_status] || "数据状态未知";
    const winner = numberText(data.estimated_winner_pct, 1, "%");
    const notWinning = numberText(data.estimated_not_winning_pct, 1, "%");
    const band90 = data.cost_90_low != null && data.cost_90_high != null
      ? `${numberText(data.cost_90_low)} – ${numberText(data.cost_90_high)}` : "—";
    const band70 = data.cost_70_low != null && data.cost_70_high != null
      ? `${numberText(data.cost_70_low)} – ${numberText(data.cost_70_high)}` : "—";
    const avgGap = data.distance_to_avg_cost_pct == null
      ? "—" : `${Number(data.distance_to_avg_cost_pct) > 0 ? "+" : ""}${numberText(data.distance_to_avg_cost_pct, 2, "%")}`;

    const metrics = [
      ["最新收盘价 / 行情日期", `${numberText(data.reference_close)} · ${data.quote_as_of || "—"}`],
      ["估算获利筹码", winner],
      ["估算未获利筹码", notWinning],
      ["90%成本带", band90],
      ["70%成本带", band70],
      ["收盘价相对平均成本", avgGap],
    ];
    const cards = metrics.map(([label, value]) => `
      <div class="suite-key-card tone-neutral" style="min-width:130px">
        <div class="suite-key-label">${escapeHtml(label)}</div>
        <div class="suite-key-value">${escapeHtml(value)}</div>
      </div>`).join("");
    const fetched = data.retrieved_at ? ` · 接收 ${data.retrieved_at}` : "";
    const providerDiagnostic = data.provider_diagnostic
      ? `<small class="muted" style="display:block;margin-top:8px">供应商取数状态：${escapeHtml(data.provider_diagnostic)}</small>`
      : "";

    host.insertAdjacentHTML("beforeend", `
      <section id="chipSupplyPressureCard" class="suite-radar-section" style="margin-top:16px">
        <div class="suite-dimension-summary">
          <h3 style="margin:0 0 6px;font-size:16px;color:var(--ink)">筹码供给 / 抛压观察</h3>
          <p style="margin:0 0 12px;color:var(--muted)">${escapeHtml(stateText)}</p>
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:9px">
          ${cards}
        </div>
        <p style="margin:12px 0 4px"><b>结构提示：</b>${escapeHtml(data.interpretation || "暂无法判断")}</p>
        ${providerDiagnostic}
        <small class="muted">来源：${escapeHtml(sourceText(data.data_source))} · 筹码日期：${escapeHtml(data.chip_as_of || "—")}${escapeHtml(fetched)}。${escapeHtml(data.caveat || "")}</small>
      </section>`);
  }

  const previousDimension = window.renderSuiteDimensionPane;
  if (typeof previousDimension === "function") {
    window.renderSuiteDimensionPane = function (payload, dimension) {
      const result = previousDimension.apply(this, arguments);
      if (dimension === "chip_structure") renderChipSupply(payload, "suitePaneChip");
      return result;
    };
  }

  const previousChipRadar = window.renderSuiteChipRadar;
  if (typeof previousChipRadar === "function") {
    window.renderSuiteChipRadar = function (payload) {
      const result = previousChipRadar.apply(this, arguments);
      renderChipSupply(payload, "suitePaneChipRadar");
      return result;
    };
  }
})();
