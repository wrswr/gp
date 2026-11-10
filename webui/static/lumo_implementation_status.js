(() => {
  const body = document.getElementById("implementationStatusBody");
  const meta = document.getElementById("implementationStatusMeta");
  if (!body || !meta) return;

  const text = (tag, value, className) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.textContent = value == null || value === "" ? "--" : String(value);
    return node;
  };

  async function loadStatus() {
    meta.textContent = "读取中";
    try {
      const response = await fetch("/api/implementation-status", { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      const list = document.createElement("div");
      list.className = "grid two";
      (Array.isArray(data.work_packages) ? data.work_packages : []).forEach((item) => {
        const card = document.createElement("article");
        card.className = "item";
        const head = document.createElement("div");
        head.className = "item-top";
        head.append(text("strong", `${item.id || "WP"} · ${item.engineering || "unknown"}`));
        head.append(text("span", item.operational || "unknown", "pill"));
        card.append(head);
        card.append(text("p", item.state || "状态未提供", "item-meta"));
        card.append(text("p", item.reason || "未提供说明", "item-meta"));
        list.append(card);
      });
      const gates = document.createElement("section");
      gates.className = "item";
      gates.append(text("strong", `发布就绪：${data.release_ready === true ? "是" : "否"}`));
      gates.append(text("p", `验证级别：${data.verification || "unknown"}`, "item-meta"));
      const gateList = document.createElement("ul");
      (Array.isArray(data.hard_gates) ? data.hard_gates : []).forEach((gate) => {
        gateList.append(text("li", gate));
      });
      gates.append(gateList);
      list.append(gates);
      body.replaceChildren(list);
      meta.textContent = `${data.scope || "engineering"} · ${data.generated_at || "时间未知"}`;
    } catch (error) {
      body.replaceChildren(text("p", `实施状态读取失败：${error.message}`, "notice status error"));
      meta.textContent = "读取失败";
    }
  }

  loadStatus();
})();
