/* Display the latest quote snapshot separately from forecast inputs. */
(() => {
  "use strict";

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[char]);
  }

  function render(payload) {
    const panel = document.getElementById("c6QuoteSnapshot");
    if (!panel) return;
    const quote = payload?.quote;
    const price = Number(quote?.price);
    if (!payload?.quoted || !quote || quote.price == null || !Number.isFinite(price) || price <= 0) {
      panel.hidden = true;
      panel.replaceChildren();
      return;
    }

    const receivedAt = payload.quote_updated_at || quote.received_at || "未提供接收时间";
    const marketDate = quote.quote_date || "未提供市场日期";
    const source = quote.source || "未知来源";
    // The current API has no independently verifiable session attestation.
    // Ignore provider/caller booleans even if they claim this was post-close.
    const postClose = "未核验";
    // This panel is deliberately presentation-only and never grants forecast use.
    const forecastInput = "禁止";
    const note = "交易时段及盘后属性未独立核验。此价格仅供展示，不作为预测锚点、特征、训练输入或历史标签。";
    panel.hidden = false;
    panel.innerHTML = `<div class="c6-quote-snapshot-title">最新报价快照 <strong>${price.toFixed(2)}</strong></div>
      <div>来源：${escapeHtml(source)} · 行情日期：${escapeHtml(marketDate)} · 服务端接收时间（UTC）：${escapeHtml(receivedAt)}</div>
      <div>盘后属性：${postClose} · 预测输入：${forecastInput}</div>
      <p>${note}</p>`;
  }

  window.lumoC6RenderQuoteSnapshot = render;
})();
