const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const sourcePath = require("node:path").join(__dirname, "..", "webui", "static", "lumo_c6_candidate_pool.js");
const source = fs.readFileSync(sourcePath, "utf8");

async function run() {
  const status = { textContent: "" };
  const authStatus = { textContent: "" };
  const archiveList = { textContent: "", children: [], replaceChildren(...items) { this.children = [...items]; this.textContent = ""; }, appendChild(item) { this.children.push(item); } };
  const username = { value: "alice" };
  const password = { value: "password" };
  const handlers = {};
  const login = { hidden: false, disabled: false,
    addEventListener(event, handler) { handlers[`login:${event}`] = handler; } };
  const logout = { hidden: true,
    addEventListener(event, handler) { handlers[`logout:${event}`] = handler; } };
  const archives = { hidden: true, disabled: false,
    addEventListener(event, handler) { handlers[`archives:${event}`] = handler; } };
  const elements = {
    scrSaveC6SnapshotStatus: status, c6AuthUsername: username,
    c6AuthPassword: password, c6AuthLogin: login, c6AuthLogout: logout,
    c6AuthStatus: authStatus, c6SnapshotArchives: archives,
    c6SnapshotArchiveList: archiveList,
  };
  const document = {
    body: { dataset: { page: "screener" } },
    getElementById(id) { return elements[id] || null; },
  };
  const calls = [];
  const authCalls = [];
  let logoutResponse = { ok: true, status: 200 };
  let rejectLogout = false;
  let nextResult = {
    ok: true,
    base_count: 120,
    total_matched: 42,
    returned: 10,
    stocks: [{ code: "600000.SH" }],
    candidate_snapshot: {
      status: "saved", query_id: "11111111-1111-4111-8111-111111111111",
      denominator: { requested: 120, included: 42, excluded: 78, not_evaluated: 0 },
    },
  };
  let queryDeferred = null;
  const window = {
    location: { href: "http://127.0.0.1:18770/screener" },
    fetchJson: async (url, options) => {
      calls.push({ url, options });
      if (queryDeferred) {
        const deferred = queryDeferred;
        queryDeferred = null;
        return new Promise((resolve) => { deferred.resolve = resolve; });
      }
      return nextResult;
    },
  };
  const fetch = async (url, options) => {
    authCalls.push({ url, options });
    if (url === "/api/c6/auth/logout") {
      if (rejectLogout) throw new Error("network unavailable");
      return logoutResponse;
    }
    if (url === "/api/c6/candidate-snapshots?limit=20") {
      return { ok: true, status: 200, json: async () => ({ success: true, returned: 1, items: [{
        query_id: "11111111-1111-4111-8111-111111111111", saved_at_utc: "2026-11-03T00:00:00Z",
        source: "fixture", denominator: { requested: 120, included: 42, excluded: 78, not_evaluated: 0 },
        provenance_status: "caller_declared_unverified",
      }] }) };
    }
    if (url === "/api/c6/candidate-snapshots/11111111-1111-4111-8111-111111111111") {
      return { ok: true, json: async () => ({ success: true, snapshot: {
        members: [{ symbol: "600000.SH", disposition: "excluded", reason: "<fixture>" }],
        snapshot_sha256: "fixture-hash",
      } }) };
    }
    return { ok: true, json: async () => ({ success: true, user: { username: "alice" }, access_token: "A".repeat(54) }) };
  };
  document.createElement = (tag) => ({ tagName: tag, style: {}, textContent: "", children: [], appendChild(item) { this.children.push(item); } });
  vm.runInNewContext(source, { document, window, URL, fetch }, { filename: sourcePath });

  await handlers["login:click"]();
  assert.equal(password.value, "", "password cleared after login");
  assert.equal(archives.hidden, false, "archive history becomes available after login");
  assert.match(authStatus.textContent, /已登录：alice/);

  const filters = { market: { exclude_st: true }, limit: 10 };
  await window.fetchJson("/api/screener/run", { method: "POST", body: JSON.stringify(filters) });
  assert.equal(calls.length, 1, "query runs once; full-pool capture is server-side");
  assert.equal(calls[0].url, "/api/screener/run");
  const sent = JSON.parse(calls[0].options.body);
  assert.deepEqual(sent.market, filters.market);
  assert.equal(sent.limit, 10);
  assert.equal(sent.persist_candidate_query, true);
  assert.equal(calls[0].options.headers.Authorization, `Bearer ${"A".repeat(54)}`);
  assert.match(status.textContent, /已归档 120 只基座成员（命中 42）/);
  assert.match(status.textContent, /来源未核验/);

  const callsBeforeInvalidQuery = calls.length;
  const invalidQuery = await window.fetchJson("/api/screener/run", {
    method: "POST", body: "{invalid-json",
  });
  assert.equal(invalidQuery.error, "candidate_query_request_invalid");
  assert.equal(calls.length, callsBeforeInvalidQuery,
    "malformed query is blocked instead of bypassing snapshot persistence");
  assert.match(status.textContent, /筛选请求无法归档/);

  nextResult = { ok: true, candidate_snapshot: { status: "failed", error: "snapshot_too_large" } };
  await window.fetchJson("/api/screener/run", { method: "POST", body: "{}" });
  assert.match(status.textContent, /快照归档失败/);
  assert.match(status.textContent, /未标记为已保存/);

  await handlers["archives:click"]();
  assert.equal(authCalls.at(-1).url, "/api/c6/candidate-snapshots?limit=20");
  assert.equal(authCalls.at(-1).options.headers.Authorization, `Bearer ${"A".repeat(54)}`);
  assert.match(archiveList.children[0].children[0].textContent, /基座 120 \/ 命中 42 \/ 排除 78/);
  assert.match(archiveList.children[0].children[0].textContent, /caller_declared_unverified/);
  const [detailButton, detail] = archiveList.children[0].children[0].children;
  assert.equal(detail.hidden, true);
  await detailButton.onclick();
  assert.equal(authCalls.at(-1).options.headers.Authorization, `Bearer ${"A".repeat(54)}`);
  assert.equal(JSON.parse(detail.textContent).members[0].reason, "<fixture>");
  await detailButton.onclick();
  assert.equal(detail.hidden, true);
  assert.equal(detail.textContent, "");

  await handlers["logout:click"]();
  assert.equal(logout.hidden, true);
  assert.equal(login.hidden, false);
  assert.equal(archives.hidden, true);
  assert.equal(archiveList.children.length, 0, "archive UI cleared on logout");
  const requestsBeforeUnauthenticatedQuery = calls.length;
  await window.fetchJson("/api/screener/run", { method: "POST", body: "{}" });
  assert.equal(calls.length, requestsBeforeUnauthenticatedQuery,
    "unauthenticated candidate query is blocked before the screener API call");
  assert.match(status.textContent, /开始选股前请先登录/);

  await handlers["login:click"]();
  const deferredQuery = { resolve: null };
  queryDeferred = deferredQuery;
  const staleQuery = window.fetchJson("/api/screener/run", { method: "POST", body: "{}" });
  await Promise.resolve();
  assert.equal(calls.at(-1).url, "/api/screener/run", "authenticated query entered the request layer");
  assert.equal(typeof deferredQuery.resolve, "function", "query response is deferred for the session-change case");
  await handlers["logout:click"]();
  deferredQuery.resolve(nextResult);
  const staleResult = await staleQuery;
  assert.equal(staleResult.ok, false);
  assert.equal(staleResult.error, "authorization_context_changed");
  assert.match(status.textContent, /已忽略旧账户查询结果/);

  await handlers["login:click"]();
  logoutResponse = { ok: false, status: 503 };
  await handlers["logout:click"]();
  assert.match(authStatus.textContent, /本页令牌已清除，但服务端撤销未确认（HTTP 503）/);
  assert.equal(login.hidden, false, "local bearer is cleared despite server revocation failure");
  const beforeFailedLogoutQuery = calls.length;
  const afterFailedLogoutQuery = await window.fetchJson("/api/screener/run", { method: "POST", body: "{}" });
  assert.equal(afterFailedLogoutQuery.error, "authorization_required");
  assert.equal(calls.length, beforeFailedLogoutQuery, "failed server revocation does not retain the client bearer");

  await handlers["login:click"]();
  rejectLogout = true;
  await handlers["logout:click"]();
  assert.match(authStatus.textContent, /本页令牌已清除，但服务端撤销未确认（network unavailable）/);

  console.log("C6_CANDIDATE_POOL_UI_OK scenarios=9");
}

run().catch((error) => { console.error(error); process.exitCode = 1; });
