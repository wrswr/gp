const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const sourcePath = require("node:path").join(__dirname, "..", "webui", "static", "lumo_c6_candidate_pool.js");
const source = fs.readFileSync(sourcePath, "utf8");

async function run() {
  const status = { textContent: "" };
  const localStatus = { textContent: "单用户本机归档" };
  const archiveList = { textContent: "", children: [], replaceChildren(...items) { this.children = [...items]; this.textContent = ""; }, appendChild(item) { this.children.push(item); } };
  const handlers = {};
  const archives = { disabled: false, addEventListener(event, handler) { handlers[`archives:${event}`] = handler; } };
  const elements = {
    scrSaveC6SnapshotStatus: status,
    c6AuthStatus: localStatus,
    c6SnapshotArchives: archives,
    c6SnapshotArchiveList: archiveList,
  };
  const document = {
    body: { dataset: { page: "screener" } },
    getElementById(id) { return elements[id] || null; },
    createElement(tag) { return { tagName: tag, style: {}, textContent: "", children: [], appendChild(item) { this.children.push(item); } }; },
  };
  const queryCalls = [];
  const archiveCalls = [];
  let archiveForbidden = false;
  let nextResult = {
    ok: true, base_count: 120, total_matched: 42, returned: 10,
    stocks: [{ code: "600000.SH" }],
    candidate_snapshot: { status: "saved", query_id: "11111111-1111-4111-8111-111111111111",
      denominator: { requested: 120, included: 42, excluded: 78, not_evaluated: 0 } },
  };
  const window = {
    location: { href: "http://127.0.0.1:18770/screener" },
    fetchJson: async (url, options) => { queryCalls.push({ url, options }); return nextResult; },
  };
  const fetch = async (url, options) => {
    archiveCalls.push({ url, options });
    if (archiveForbidden) return { ok: false, status: 403,
      json: async () => ({ success: false, error: "remote_read_auth_required" }) };
    if (url === "/api/c6/candidate-snapshots?limit=20") {
      return { ok: true, status: 200, json: async () => ({ success: true, returned: 2, items: [
        { query_id: "11111111-1111-4111-8111-111111111111", saved_at_utc: "2026-11-03T00:00:00Z",
          source: "fixture", denominator: { requested: 120, included: 42, excluded: 78, not_evaluated: 0 },
          provenance_status: "caller_declared_unverified" },
        { query_id: "22222222-2222-4222-8222-222222222222", source: "fixture",
          denominator: {}, provenance_status: "unknown" },
      ] }) };
    }
    if (url === "/api/c6/candidate-snapshots/11111111-1111-4111-8111-111111111111") {
      return { ok: true, json: async () => ({ success: true, snapshot: {
        members: [{ symbol: "600000.SH", disposition: "excluded", reason: "<fixture>" }],
        snapshot_sha256: "fixture-hash",
      } }) };
    }
    return { ok: false, status: 404, json: async () => ({ success: false, error: "not_found" }) };
  };
  vm.runInNewContext(source, { document, window, URL, fetch }, { filename: sourcePath });

  const filters = { market: { exclude_st: true }, limit: 10 };
  await window.fetchJson("/api/screener/run", { method: "POST", body: JSON.stringify(filters) });
  assert.equal(queryCalls.length, 1, "query runs once and full-pool capture is server-side");
  assert.equal(queryCalls[0].url, "/api/screener/run");
  const sent = JSON.parse(queryCalls[0].options.body);
  assert.deepEqual(sent.market, filters.market);
  assert.equal(sent.limit, 10);
  assert.equal(sent.persist_candidate_query, true);
  assert.equal(queryCalls[0].options.headers, undefined, "local mode does not invent an application bearer token");
  assert.equal(queryCalls[0].options.credentials, "same-origin");
  assert.match(status.textContent, /已归档 120 只基座成员（命中 42）/);
  assert.match(status.textContent, /来源未核验/);

  const callsBeforeInvalidQuery = queryCalls.length;
  const invalidQuery = await window.fetchJson("/api/screener/run", { method: "POST", body: "{invalid-json" });
  assert.equal(invalidQuery.error, "candidate_query_request_invalid");
  assert.equal(queryCalls.length, callsBeforeInvalidQuery,
    "malformed query is blocked instead of bypassing snapshot persistence");
  assert.match(status.textContent, /筛选请求无法归档/);

  nextResult = { ok: true, candidate_snapshot: { status: "failed", error: "snapshot_too_large" } };
  await window.fetchJson("/api/screener/run", { method: "POST", body: "{}" });
  assert.match(status.textContent, /快照归档失败/);
  assert.match(status.textContent, /未标记为已保存/);

  await handlers["archives:click"]();
  assert.equal(archiveCalls.at(-1).url, "/api/c6/candidate-snapshots?limit=20");
  assert.equal(archiveCalls.at(-1).options.credentials, "same-origin");
  assert.equal(archiveCalls.at(-1).options.headers, undefined);
  assert.match(archiveList.children[0].children[0].textContent, /基座 120 \/ 命中 42 \/ 排除 78/);
  assert.match(archiveList.children[0].children[0].textContent, /caller_declared_unverified/);
  assert.match(archiveList.children[0].children[1].textContent, /基座 \? \/ 命中 \? \/ 排除 \? \/ 未评估 \?/,
    "missing counters stay unknown instead of becoming zero");
  const [detailButton, detail] = archiveList.children[0].children[0].children;
  assert.equal(detail.hidden, true);
  await detailButton.onclick();
  assert.equal(archiveCalls.at(-1).options.credentials, "same-origin");
  assert.equal(archiveCalls.at(-1).options.headers, undefined);
  assert.equal(JSON.parse(detail.textContent).members[0].reason, "<fixture>");
  await detailButton.onclick();
  assert.equal(detail.hidden, true);
  assert.equal(detail.textContent, "");

  archiveForbidden = true;
  await handlers["archives:click"]();
  assert.match(localStatus.textContent, /读取归档失败：remote_read_auth_required/,
    "remote authorization failure remains visible without leaking archive content");

  console.log("C6_CANDIDATE_POOL_UI_OK scenarios=6");
}

run().catch((error) => { console.error(error); process.exitCode = 1; });
