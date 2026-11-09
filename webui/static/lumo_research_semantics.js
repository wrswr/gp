(() => {
  "use strict";

  const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);

  const previous = window.renderSuiteProbabilityPane;
  if (typeof previous !== "function") return;

  window.renderSuiteProbabilityPane = function (payload) {
    const result = previous.apply(this, arguments);
    const scenario = payload?.overview?.scenario_probability;
    if (scenario?.score_type !== "model_vote_share_not_probability") return result;

    const host = document.getElementById("suitePaneProbability");
    if (!host) return result;
    const labels = host.querySelectorAll(".suite-key-signals .suite-key-label");
    const replacements = ["看涨票数占比", "看跌票数占比", "震荡票数占比"];
    replacements.forEach((label, index) => {
      if (labels[index]) labels[index].textContent = label;
    });

    const section = host.querySelector(".suite-radar-section");
    if (section && !section.querySelector("#suiteVoteShareNote")) {
      section.insertAdjacentHTML("beforeend", `
        <p id="suiteVoteShareNote" class="suite-empty-note" style="margin:8px 0 0">
          ${escapeHtml(scenario.interpretation || "这些百分比只描述模型票数构成，不是未来涨跌概率，也未按未来结果校准。")}
          正式推荐资格与研究排序状态保持原样。
        </p>`);
    }

    const chart = document.getElementById("suiteProbBigDonut");
    if (chart && typeof Plotly !== "undefined" && typeof Plotly.restyle === "function") {
      Plotly.restyle(chart, { labels: [["看涨票数", "看跌票数", "观望票数"]] });
    }
    return result;
  };
})();
