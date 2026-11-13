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
      const policy = data.development_data_policy || {};
      if (policy.status === "usable_when_present") {
        const policyCard = document.createElement("article");
        policyCard.className = "item";
        policyCard.append(text("strong", "开发环境数据使用"));
        policyCard.append(text("p", policy.meaning || "本地已有数据可用于开发研判。", "item-meta"));
        policyCard.append(text("p", policy.historical_replay || "历史 PIT 只影响历史回放结论，不代表数据授权状态。", "item-meta"));
        list.append(policyCard);
      }
      (Array.isArray(data.work_packages) ? data.work_packages : []).forEach((item) => {
        const card = document.createElement("article");
        card.className = "item";
        const head = document.createElement("div");
        head.className = "item-top";
        head.append(text("strong", `${item.id || "WP"} · ${item.engineering || "unknown"}`));
        const operationalLabel = item.id === "W0" && policy.status === "usable_when_present"
          ? "开发用途可用"
          : (item.operational || "unknown");
        head.append(text("span", operationalLabel, "pill"));
        card.append(head);
        const stateLabel = item.id === "W0" && policy.status === "usable_when_present"
          ? "按项目约定使用本地已取得的数据进行开发研判"
          : (item.state || "状态未提供");
        card.append(text("p", stateLabel, "item-meta"));
        card.append(text("p", item.reason || "未提供说明", "item-meta"));
        list.append(card);
      });
      const gates = document.createElement("section");
      gates.className = "item";
      gates.append(text("strong", `生产发布就绪：${data.release_ready === true ? "是" : "否"}`));
      gates.append(text("p", `验证级别：${data.verification || "unknown"}`, "item-meta"));
      gates.append(text("p", "以下门槛用于生产发布和历史回放结论；不撤销开发环境使用已取得数据的约定。", "item-meta"));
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
