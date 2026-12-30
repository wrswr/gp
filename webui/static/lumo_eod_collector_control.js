(() => {
    const toggle = document.getElementById("eodCollectorEnabled");
    if (!toggle) return;
    const statusEl = document.getElementById("eodCollectorStatus");
    const summaryEl = document.getElementById("eodCollectorSummary");
    const runBadgeEl = document.getElementById("eodCollectorRunBadge");
    const sliderEl = document.getElementById("eodCollectorSlider");
    const configStateEl = document.getElementById("eodCollectorConfigState");
    const retryBtnEl = document.getElementById("eodCollectorRetryBtn");
    const runNowBtnEl = document.getElementById("eodCollectorRunNowBtn");
    const lastEl = document.getElementById("eodCollectorLastRun");
    const nextEl = document.getElementById("eodCollectorNextRun");
    const errorEl = document.getElementById("eodCollectorError");
    const pinganClientEl = document.getElementById("pinganTerminalStatus");
    const pinganSummaryEl = document.getElementById("pinganTerminalSummary");
    const scheduleEl = document.getElementById("eodCollectorSchedule");
    const blockersEl = document.getElementById("eodCollectorBlockers");
    const rosterInput = document.getElementById("eodCollectorStockCodes");
    const rosterCountEl = document.getElementById("eodCollectorRosterCount");
    const rosterStatusEl = document.getElementById("eodCollectorRosterStatus");
    let rosterDirty = false;
    let rosterRevision = 0;
    let rosterSaveInFlight = false;
    let rosterSaveTimer = null;
    const labels = {
        worker_unavailable: "后台采集服务未启动",
        disabled: "已关闭",
        waiting: "后台待命",
        running: "正在采集",
        blocked: "前置条件未满足",
        waiting_for_candidate_list: "等待当日研判候选名单",
        retry_wait: "等待补缺重试",
        ready: "最近一次采集完成",
        partial: "最近一次采集不完整",
        not_ready: "最近一次采集未就绪",
        failed: "最近一次采集异常",
        already_recorded: "今日批次已记录"
    };
    async function call(enabled) {
        const options = { method: enabled === undefined ? "GET" : "POST", headers: {} };
        if (enabled !== undefined) {
            options.headers["Content-Type"] = "application/json";
            options.body = JSON.stringify({ enabled });
        }
        const response = await fetch("/api/settings/eod-collector", options);
        const payload = await response.json();
        if (!response.ok) {
            const error = new Error(payload.error || "读取采集状态失败");
            error.payload = payload;
            throw error;
        }
        return payload;
    }
    function scheduleRosterSave(delay = 700) {
        if (rosterSaveTimer) window.clearTimeout(rosterSaveTimer);
        rosterSaveTimer = window.setTimeout(() => {
            rosterSaveTimer = null;
            void saveRoster();
        }, delay);
    }
    async function saveRoster() {
        if (!rosterInput || !rosterDirty || rosterSaveInFlight) return;
        const revision = rosterRevision;
        const stockCodes = rosterInput.value
            .split(/[\r\n,，;；、\t ]+/)
            .map((item) => item.trim())
            .filter(Boolean);
        rosterSaveInFlight = true;
        let saved = false;
        if (rosterStatusEl) rosterStatusEl.textContent = "正在保存名单配置…";
        try {
            const response = await fetch("/api/settings/eod-collector/roster", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ stock_codes: stockCodes }),
            });
            const payload = await response.json();
            if (!response.ok) throw new Error(payload.error || "名单保存失败");
            saved = true;
            rosterDirty = revision !== rosterRevision;
            render(payload);
            if (rosterStatusEl) {
                rosterStatusEl.textContent = rosterDirty
                    ? "已保存上一版，检测到更新的输入，继续保存…"
                    : "已自动保存 " + Number(payload.stock_codes_count || 0) + " 只；仅保存配置，后台按计划采集。";
            }
        } catch (error) {
            if (rosterStatusEl) rosterStatusEl.textContent = "保存失败：" + (error.message || "请检查股票代码");
            toggle.disabled = true;
        } finally {
            rosterSaveInFlight = false;
            if (rosterDirty && (saved || revision !== rosterRevision)) scheduleRosterSave(0);
        }
    }
    const resultLabels = {
        ready: "成功",
        partial: "部分完成",
        not_ready: "未就绪",
        failed: "失败",
        running: "采集中",
        already_recorded: "今日已完成",
        waiting_for_candidate_list: "等待候选池",
    };
    function formatShanghaiTime(raw) {
        if (!raw) return "";
        const dt = new Date(raw);
        if (Number.isNaN(dt.getTime())) return String(raw);
        const parts = new Intl.DateTimeFormat("zh-CN", {
            timeZone: "Asia/Shanghai",
            year: "numeric", month: "2-digit", day: "2-digit",
            hour: "2-digit", minute: "2-digit", hour12: false,
        }).formatToParts(dt);
        const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
        return `${map.year}-${map.month}-${map.day} ${map.hour}:${map.minute}`;
    }
    function render(data) {
        toggle.checked = Boolean(data.enabled);
        toggle.disabled = !data.enabled && (!data.can_enable || rosterDirty);
        if (retryBtnEl) retryBtnEl.hidden = true;
        const workerUnavailable = data.worker_state === "worker_unavailable";
        const workerRunning = data.worker_state === "running";
        if (runNowBtnEl) {
            if (workerUnavailable) {
                runNowBtnEl.disabled = true;
                runNowBtnEl.textContent = "立即补跑";
                runNowBtnEl.title = "后台采集服务未启动，暂不可补跑";
            } else if (workerRunning) {
                runNowBtnEl.disabled = true;
                runNowBtnEl.textContent = "采集中…";
                runNowBtnEl.title = "后台正在执行盘后采集，请等待本轮完成";
            } else {
                runNowBtnEl.disabled = false;
                runNowBtnEl.textContent = "立即补跑";
                runNowBtnEl.title = "立即触发一次盘后采集补跑";
            }
        }
        if (sliderEl) sliderEl.classList.toggle("is-paused", Boolean(data.enabled) && workerUnavailable);
        if (configStateEl) {
            configStateEl.textContent = data.enabled
                ? (workerUnavailable ? "配置：开（服务未启）" : "配置：开")
                : "配置：关";
            configStateEl.className = "switch-state-text " + (data.enabled ? (workerUnavailable ? "is-paused" : "is-on") : "");
        }
        if (runBadgeEl) {
            if (workerRunning) {
                runBadgeEl.className = "sched-badge is-running";
                runBadgeEl.textContent = "采集中";
            } else if (!data.enabled) {
                runBadgeEl.className = "sched-badge is-off";
                runBadgeEl.textContent = "已关闭";
            } else if (workerUnavailable) {
                runBadgeEl.className = "sched-badge is-paused";
                runBadgeEl.textContent = "已暂停（服务未启）";
            } else {
                runBadgeEl.className = "sched-badge is-running";
                runBadgeEl.textContent = "运行中（待命）";
            }
        }
        if (rosterInput && !rosterDirty) {
            rosterInput.value = Array.isArray(data.stock_codes) ? data.stock_codes.join("\n") : "";
        }
        if (rosterCountEl) {
            const count = Number(data.stock_codes_count || 0);
            const source = data.stock_roster_source || "unknown";
            rosterCountEl.textContent = data.stock_roster_error
                ? `已保存名单读取失败：${data.stock_roster_error}`
                : source === "manual_roster"
                    ? `手工名单：${count} 只股票`
                    : data.stock_roster_status === "ready"
                        ? `当日研判候选池：${count} 只（${data.stock_roster_lineage_status || "lineage 未知"}）`
                        : "当日研判候选池尚未生成；可手工填写名单，后台会等待名单而不请求行情";
        }
        const stateText = (data.enabled && (!data.worker_state || data.worker_state === "disabled"))
            ? "已开启（待命中）"
            : (labels[data.worker_state] || data.worker_state || "未知");
        statusEl.textContent = stateText + (data.enabled ? " · 关闭页面后仍由后台服务运行" : "");
        const rosterMode = data.stock_roster_source === "manual_roster" ? "使用手工名单" : "自动跟随当日候选池";
        summaryEl.textContent = (data.enabled ? "后台采集已开启" : "后台采集已关闭") + " · " + rosterMode;
        const lastResultText = data.last_result
            ? (resultLabels[data.last_result] || data.last_result)
            : (workerRunning ? "采集中…" : "尚无结果");
        lastEl.textContent = (data.last_run_at || data.last_attempt_trade_date)
            ? "最近运行：" + (data.last_attempt_trade_date || "--") + " · " + lastResultText
                + (data.last_run_at ? "（" + formatShanghaiTime(data.last_run_at) + "）" : "")
            : "最近运行：尚无记录";
        nextEl.textContent = data.next_run_at
            ? "下次运行：" + formatShanghaiTime(data.next_run_at) + "（北京时间）"
            : "下次运行：等待后台服务";
        if (scheduleEl) scheduleEl.textContent = "计划：" + (data.schedule || "工作日 16:30（Asia/Shanghai）");
        if (errorEl) {
            const detail = data.last_result_detail;
            const objectDetail = detail && typeof detail === "object" && !Array.isArray(detail) ? detail : {};
            const sourceDetails = objectDetail.source_details || {};
            const pingan = sourceDetails.pingan_terminal_inbox_import
                || objectDetail.pingan_terminal || objectDetail;
            const importState = pingan && typeof pingan === "object" ? pingan.status : "";
            const importText = importState && importState !== "not_selected" && importState !== "not_checked"
                ? "平安终端批次：" + importState
                    + (Number.isFinite(Number(pingan.accepted_batch_count))
                        ? ` · 已接收 ${Number(pingan.accepted_batch_count)} 批 / ${Number(pingan.file_count || 0)} 个文件`
                        : "")
                : "";
            const cache = objectDetail.cache_write || {};
            const cacheText = cache.status === "written"
                ? `本地行情库写入 ${Number(cache.written_rows || 0)} 行`
                : cache.status && cache.status !== "disabled" && cache.status !== "not_recorded"
                    ? "本地行情库：" + cache.status
                    : "";
            const providers = sourceDetails.providers && typeof sourceDetails.providers === "object"
                ? sourceDetails.providers : {};
            const marketWide = objectDetail.market_wide_daily && typeof objectDetail.market_wide_daily === "object"
                ? objectDetail.market_wide_daily : {};
            const marketWideUniverse = marketWide.universe && typeof marketWide.universe === "object"
                ? marketWide.universe : {};
            const providerText = Object.entries(providers)
                .map(([name, stats]) => {
                    if (name === "tushare_batch" && (Number(marketWide.expected_rows || 0) > 0
                            || Number(marketWideUniverse.provider_rows || 0) > 0)) {
                        return `${name} 原始接口 ${Number(marketWideUniverse.provider_rows || stats.returned || 0)} 行；主板有效 ${Number(marketWide.received_rows || 0)}/${Number(marketWide.expected_rows || 0)} 行；候选名单 ${Number(stats.stocks_attempted || 0)} 只`;
                    }
                    return `${name} 返回 ${Number(stats.returned || 0)} / 目标 ${Number(stats.stocks_attempted || 0)} 只`;
                })
                .join("，");
            errorEl.textContent = data.last_error
                ? "最近错误：" + data.last_error
                : [cacheText, importText, providerText ? "来源返回/尝试：" + providerText : ""].filter(Boolean).join("；");
        }
        const blockers = Array.isArray(data.blockers) ? data.blockers : [];
        blockersEl.textContent = blockers.length ? "开启前需完成：" + blockers.join("；") : "";
    }
    async function refreshPingAnStatus() {
        if (!pinganClientEl) return;
        try {
            const response = await fetch("/api/status/pingan-terminal", { cache: "no-store" });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || "状态读取失败");
            let message;
            if (!data.bridge_running) {
                message = "平安客户端：无法检测（Windows 采集桥未运行）";
            } else if (data.client_state === "opened") {
                const work = data.bridge_state === "processing" ? " · 正在处理采集请求" : " · 采集桥在线";
                message = "平安客户端：已打开" + work + "；登录状态请在客户端确认";
            } else if (data.client_state === "not_open") {
                message = "平安客户端：未打开；手动打开后会自动识别 · 采集桥在线";
            } else if (data.client_state === "ambiguous") {
                message = "平安客户端：检测到多个窗口；采集请求等待只剩一个窗口";
            } else {
                message = "平安客户端：状态未知；采集桥在线";
            }
            if (data.last_error && data.bridge_state === "error") message += " · 最近错误：" + data.last_error;
            pinganClientEl.textContent = message;
            if (pinganSummaryEl) pinganSummaryEl.textContent = message.split("；")[0];
        } catch (error) {
            const message = "平安客户端：状态读取失败（" + (error.message || "未知错误") + "）";
            pinganClientEl.textContent = message;
            if (pinganSummaryEl) pinganSummaryEl.textContent = "平安客户端：状态读取失败";
        }
    }
    async function refresh() {
        try { render(await call()); }
        catch (error) {
            toggle.disabled = true;
            statusEl.textContent = "状态读取失败：" + error.message;
            summaryEl.textContent = "后台状态不可用";
            if (runBadgeEl) { runBadgeEl.className = "sched-badge is-error"; runBadgeEl.textContent = "连接异常"; }
            if (configStateEl) { configStateEl.textContent = "未知"; configStateEl.className = "switch-state-text"; }
            if (retryBtnEl) retryBtnEl.hidden = false;
        }
    }
    if (retryBtnEl) {
        retryBtnEl.addEventListener("click", () => { void refresh(); });
    }
    if (rosterInput) {
        rosterInput.addEventListener("input", () => {
            rosterRevision += 1;
            rosterDirty = true;
            toggle.disabled = true;
            if (rosterStatusEl) rosterStatusEl.textContent = "检测到修改，稍后自动保存；不会因此立即取行情。";
            scheduleRosterSave();
        });
    }
    toggle.addEventListener("change", async () => {
        const desired = toggle.checked;
        toggle.disabled = true;
        statusEl.textContent = desired ? "正在启用后台采集…" : "正在提交关闭请求…";
        try {
            render(await call(desired));
            if (desired) window.setTimeout(() => { void refresh(); }, 3000);
            statusEl.textContent = desired
                ? "已启用；关闭页面不影响后台采集。"
                : "已关闭；当前批次完成后不再启动后续采集。";
        } catch (error) {
            toggle.checked = !desired;
            const blockers = error.payload && Array.isArray(error.payload.blockers) ? error.payload.blockers : [];
            toggle.disabled = desired && blockers.length > 0;
            statusEl.textContent = blockers.length ? "无法启用：" + blockers.join("；") : "操作失败：" + error.message;
        }
    });
    refresh();
    refreshPingAnStatus();
    window.setInterval(() => { if (!document.hidden) refresh(); }, 30000);
    window.setInterval(() => { if (!document.hidden) refreshPingAnStatus(); }, 5000);
})();
