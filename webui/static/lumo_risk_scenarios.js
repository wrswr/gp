(() => {
  const previous = window.renderSuiteRiskControl;
  if (typeof previous !== "function") return;
  window.renderSuiteRiskControl = function (payload) {
    previous.apply(this, arguments);
    const data = payload?.risk_scenarios;
    const host = document.getElementById("suitePaneRiskControl");
    if (!data || !host) return;

    const section = document.createElement("section");
    section.className = "suite-radar-section";
    const add = (tag, text) => {
      const el = document.createElement(tag);
      el.textContent = text;
      section.append(el);
    };
    add("h3", "盘后历史风险情景");
    if (data.anchor_trade_date) add("p", "行情锚点 " + data.anchor_trade_date);
    if (data.freshness_status === "stale") {
      const expected = data.expected_anchor_trade_date || "最新交易日";
      add("p", "当前本地仅有已核验行情截至 " + data.anchor_trade_date +
        "；官方最新完成日为 " + expected + "，滞后 " + data.data_lag_sessions +
        " 个交易日。以下为截至行情锚点的历史统计，不代表最新一日走势。");
    }
    const reasonText = {
      calendar_unavailable: "本地交易日历不可用",
      daily_anchor_unavailable: "缺少锚点日线收盘数据",
      local_qfq_snapshot_unavailable: "本地没有可核验的前复权历史行情",
      local_qfq_anchor_contract_invalid: "前复权锚点或来源合同未通过核验，未计算风险情景",
      local_qfq_snapshot_stale: "本地前复权行情落后超过一个交易日，未计算风险情景",
      latest_completed_session_not_yet_in_local_snapshot: "最新交易日日线尚未完成入库；本结果只统计已核验的本地行情",
    };
    const hasHorizons = data.horizons && Object.keys(data.horizons).length > 0;
    if (data.reason && reasonText[data.reason] && data.reason !== "latest_completed_session_not_yet_in_local_snapshot") {
      add("p", reasonText[data.reason]);
    } else if (!hasHorizons && !data.reason) {
      add("p", "风险情景暂不可用，当前没有可展示的历史窗口结果");
    }
    const pct = value => value.toFixed(2) + "%";
    for (const horizon of ["3", "5"]) {
      const row = data.horizons?.[horizon];
      if (!row) continue;
      const label = horizon + " 个交易日 · " + row.eligible_windows + " 个历史窗口";
      add("h4", label);
      if (!Number.isFinite(row.return_p10)) {
        add("p", "样本不足，至少需要 " + row.minimum_windows + " 个窗口");
        continue;
      }
      add("p", "期末收盘收益第 10 至 90 百分位 " + pct(row.return_p10) + " 至 " +
        pct(row.return_p90) + "，中位数 " + pct(row.return_median));
      add("p", "期间最差收盘收益的第 10 百分位 " + pct(row.worst_close_return_p10));
      const simulation = row.monte_carlo;
      const band = simulation?.worst_close_p10_resampling_p05_p95;
      if (band?.length === 2 && band.every(Number.isFinite)) {
        add("p", "蒙特卡洛重抽样 " + simulation.replicates + " 次，最差收盘收益下行分位的重抽样区间 " +
          pct(band[0]) + " 至 " + pct(band[1]));
      }
    }
    add("small", "基于不重叠的历史收盘窗口，供盘后风险参考。");
    host.append(section);
  };
})();
