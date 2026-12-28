/*
 * Render the local watchlist before waiting for the batched quote request.
 * Repeated refreshes share one request; failed quote refreshes keep prior values.
 */
(() => {
    const quoteFields = [
        "price", "change_pct", "change_amount", "main_net_inflow",
        "quote_date", "quote_time", "source", "sector", "boards",
    ];

    function renderWithStatus() {
        renderWatchlistPage();
        const meta = document.querySelector("#watchlistMeta");
        if (!meta) return;
        const count = Array.isArray(state.watchlist) ? state.watchlist.length : 0;
        if (state.watchlistLoadingQuotes) {
            meta.textContent = `${count} 只 · 本地自选已显示 · 行情扫描中`;
        } else if (state.watchlistError && state.watchlistLoaded) {
            meta.textContent = `${count} 只 · 沿用上次有效行情；取数失败`;
        } else if (state.watchlistQuoteUpdatedAt) {
            const time = new Date(state.watchlistQuoteUpdatedAt);
            const label = Number.isNaN(time.getTime()) ? state.watchlistQuoteUpdatedAt
                : time.toLocaleTimeString("zh-CN", { hour12: false });
            meta.textContent = `${count} 只 · 批量取数完成 ${label}`;
        }
        const alertsMeta = document.querySelector("#wlAlertsMeta");
        if (alertsMeta && !state.watchlistQuotesInitialLoaded) {
            alertsMeta.textContent = state.watchlistError
                ? "· 行情读取失败，提醒未扫描"
                : "· 行情加载后扫描";
        }
    }

    window.loadWatchlist = async function loadWatchlist() {
        if (state.watchlistLoadPromise) return state.watchlistLoadPromise;
        const task = (async () => {
            const previousRows = new Map((state.watchlist || []).map((item) => [
                normalizeStockCode(item.code), item,
            ]));
            const previousSummary = state.watchlistSummary;
            state.watchlistError = "";
            state.watchlistLoadingQuotes = true;

            try {
                const local = await fetchJson("/api/watchlist/codes");
                if (!Array.isArray(local.items)) throw new Error("本地自选清单格式异常");
                state.watchlist = local.items.map((item) => {
                    const code = normalizeStockCode(item.code);
                    const old = previousRows.get(code) || {};
                    const name = item.name && item.name !== item.code ? item.name : (old.name || item.name || item.code);
                    return { ...old, ...item, code, name };
                });
                state.watchlistSet = new Set(state.watchlist.map((item) => normalizeStockCode(item.code)));
                state.watchlistLoaded = true;
                state.watchlistNotice = local.storage_notice || "";
                state.watchlistSummary = previousSummary;
                renderWithStatus();
            } catch (error) {
                state.watchlistLoadingQuotes = false;
                state.watchlistError = error.message || "本地自选读取失败";
                renderWithStatus();
                throw error;
            }

            try {
                const payload = await fetchJson("/api/watchlist");
                if (!Array.isArray(payload.items)) throw new Error("行情返回格式异常");
                state.watchlist = payload.items.map((item) => {
                    const code = normalizeStockCode(item.code);
                    const old = previousRows.get(code) || state.watchlist.find((row) => row.code === code) || {};
                    const hasQuote = item.price != null || item.change_pct != null
                        || item.quote_date || item.quote_time;
                    const merged = { ...old, ...item, code };
                    if (!hasQuote) {
                        for (const field of quoteFields) {
                            if (old[field] != null) merged[field] = old[field];
                        }
                    }
                    if (!item.name || item.name === item.code) merged.name = old.name || item.name || code;
                    return merged;
                });
                state.watchlistSummary = payload.summary || previousSummary;
                state.watchlistQuoteUpdatedAt = payload.updated_at || state.watchlistQuoteUpdatedAt || null;
                state.watchlistNotice = payload.storage_notice || "";
                state.watchlistError = "";
                state.watchlistLoadingQuotes = false;
                state.watchlistQuotesInitialLoaded = true;
                renderWithStatus();
                return payload;
            } catch (error) {
                state.watchlistError = error.message || "批量行情读取失败";
                state.watchlistLoadingQuotes = false;
                state.watchlistSummary = previousSummary;
                renderWithStatus();
                // The local list and any prior quote values remain usable.
                return { items: state.watchlist, summary: previousSummary, stale: true, error: state.watchlistError };
            }
        })();
        state.watchlistLoadPromise = task;
        try {
            return await task;
        } finally {
            if (state.watchlistLoadPromise === task) state.watchlistLoadPromise = null;
        }
    };

    window.refreshWatchlist = async function refreshWatchlist() {
        const result = await window.loadWatchlist();
        renderWithStatus();
        return result;
    };
    // The main bundle can finish before this later script is evaluated. Render
    // once so the alert module sees the completed quote state and starts its
    // own request without delaying the first quote response.
    if (state.watchlistQuotesInitialLoaded) renderWithStatus();
})();
