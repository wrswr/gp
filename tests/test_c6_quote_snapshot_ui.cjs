const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const sourcePath = require("node:path").join(__dirname, "..", "webui", "static", "lumo_c6_quote_snapshot.js");
const source = fs.readFileSync(sourcePath, "utf8");

const panel = {
  hidden: true,
  innerHTML: "",
  replaceChildren() { this.innerHTML = ""; },
};
const document = { getElementById(id) { return id === "c6QuoteSnapshot" ? panel : null; } };
const window = {};
vm.runInNewContext(source, { document, window }, { filename: sourcePath });

const payload = {
  quoted: true,
  quote_updated_at: "2026-11-03T09:30:00+00:00",
  quote: { price: 12.34, quote_date: "2026-11-03", source: "<provider>",
    received_at: "2026-11-03T09:30:00+00:00", post_close_verified: false,
    forecast_input_allowed: true },
  records: [{ date: "2026-11-02", close: 10 }],
};
const frozenPayload = JSON.stringify(payload);
window.lumoC6RenderQuoteSnapshot(payload);
assert.equal(panel.hidden, false);
assert.match(panel.innerHTML, /12\.34/);
assert.match(panel.innerHTML, /&lt;provider&gt;/);
assert.match(panel.innerHTML, /盘后属性未独立核验/);
assert.match(panel.innerHTML, /服务端接收时间（UTC）/);
assert.match(panel.innerHTML, /盘后属性：未核验 · 预测输入：禁止/);
assert.match(panel.innerHTML, /不作为预测锚点、特征、训练输入或历史标签/);
assert.equal(JSON.stringify(payload), frozenPayload, "display must not mutate forecast or price inputs");

const markedPostClose = {
  quoted: true,
  quote: { price: 12.34, quote_date: "2026-11-03", source: "test",
    received_at: "2026-11-03T09:30:00+00:00", post_close_verified: true,
    market_session_status: "verified", forecast_input_allowed: true },
};
window.lumoC6RenderQuoteSnapshot(markedPostClose);
assert.match(panel.innerHTML, /盘后属性：未核验 · 预测输入：禁止/);
assert.match(panel.innerHTML, /交易时段及盘后属性未独立核验/);
assert.doesNotMatch(panel.innerHTML, /预测输入：已获准/);

const conflictingTimestamps = {
  ...payload,
  quote_updated_at: "SERVER_RECEIVED_AT",
  quote: { ...payload.quote, received_at: "UNTRUSTED_PROVIDER_TIMESTAMP" },
};
window.lumoC6RenderQuoteSnapshot(conflictingTimestamps);
assert.match(panel.innerHTML, /SERVER_RECEIVED_AT/);
assert.doesNotMatch(panel.innerHTML, /UNTRUSTED_PROVIDER_TIMESTAMP/);

window.lumoC6RenderQuoteSnapshot({ quoted: false, quote: null });
assert.equal(panel.hidden, true);
assert.equal(panel.innerHTML, "");
console.log("C6_QUOTE_SNAPSHOT_UI_OK scenarios=4");
