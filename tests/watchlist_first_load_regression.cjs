const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = path.resolve(__dirname, "..");
const responsivePath = path.join(root, "webui", "static", "lumo_watchlist_responsive.js");
const desktopPath = path.join(root, "webui", "static", "lumo_desktop_app.js");
const calls = [];
let finishQuotes;
const state = {
  watchlist: [{ code: "600000", name: "浦发银行", price: 10, change_pct: 1.2 }],
  watchlistSummary: null,
  watchlistLoaded: true,
};
const context = {
  state,
  window: {},
  document: { querySelector: () => null },
  normalizeStockCode: (code) => String(code || "").replace(/\D/g, "").slice(-6).padStart(6, "0"),
  renderWatchlistPage() {},
  fetchJson(url) {
    calls.push(url);
    if (url === "/api/watchlist/codes") {
      return Promise.resolve({ items: [{ code: "600000", name: "浦发银行" }] });
    }
    return new Promise((resolve) => {
      finishQuotes = () => resolve({
        items: [{ code: "600000", name: "浦发银行", price: 10.5, change_pct: 1.5 }],
        summary: { quoted: 1 }, updated_at: "2026-12-27T10:00:00+08:00",
      });
    });
  },
  Date,
  Map,
  Set,
};

vm.runInNewContext(fs.readFileSync(responsivePath, "utf8"), context, { filename: responsivePath });
(async () => {
  const first = context.window.loadWatchlist();
  const second = context.window.refreshWatchlist();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(calls, ["/api/watchlist/codes", "/api/watchlist"]);
  finishQuotes();
  const [loaded] = await Promise.all([first, second]);
  assert.equal(loaded.items[0].price, 10.5);
  assert.equal(state.watchlist[0].change_pct, 1.5);
  assert.equal(state.watchlistQuotesInitialLoaded, true);
  const desktop = fs.readFileSync(desktopPath, "utf8");
  assert.match(desktop, /if\(state\.watchlistLoadPromise\)return state\.watchlistLoadPromise/);
  assert.match(desktop, /state\.watchlistQuotesInitialLoaded&&o\(\)/);
  assert.match(desktop, /数据陈旧/);
  assert.match(desktop, /板块未识别/);
  assert.match(desktop, /action_key:"watchlist_refresh"/);
  process.stdout.write("watchlist first-load shared request, deferred alerts and stale label verified\n");
})().catch((error) => {
  process.stderr.write(`${error.stack || error}\n`);
  process.exitCode = 1;
});
