// Usage overview: KPI cards plus the interactive dashboard embedded inline —
// the embed is the same /usage/dashboard document the ETL writes alongside this
// snapshot, so the two faces share one pipeline and never drift apart.
(() => {
  const $ = (s) => document.querySelector(s);
  const fmtMoney = (v) => v == null ? "—" : "$" + v.toFixed(v > 0 && v < 0.01 ? 4 : 2);
  const fmtCredit = (v) => v == null ? "—" : fmtInt(v) + " 点";
  const fmtInt = (v) => (v == null ? "—" : v.toLocaleString("en-US"));
  let D = null;
  let loaded = false;
  let loading = false;
  const card = $("#usageCard");
  const refreshBtn = $("#usageRefreshBtn");
  const feedback = $("#usageRefreshInfo");
  const empty = $("#usageUnavailable");
  const dashFrame = $("#usageDashboardFrame");
  let dashRO = null;
  const hasUsd = () => (D.kpi.codex_requests ?? (D.kpi.cost != null)) > 0;
  const hasCredits = () => (D.kpi.gateway_requests ?? (D.kpi.credit != null)) > 0;

  // KPI 卡片 + 页脚口径说明（与看板同源快照，口径一致）
  function renderKpis() {
    const k = D.kpi, box = $("#usageKpis");
    const items = [[fmtInt(k.requests), "请求次数"]];
    if (hasCredits()) items.push([fmtCredit(k.credit), "WorkBuddy 网关消耗"]);
    if (hasUsd()) items.push([fmtMoney(k.cost), "CC Switch 成本"]);
    if (k.cache_rate != null) items.push([k.cache_rate + "%", "缓存命中率"]);
    box.textContent = "";
    for (const [v, t] of items) {
      const div = document.createElement("div");
      div.className = "usage-kpi";
      const val = document.createElement("div"); val.className = "v"; val.textContent = v;
      const cap = document.createElement("div"); cap.className = "k"; cap.textContent = t;
      div.append(val, cap);
      box.appendChild(div);
    }
    $("#usageMeta").textContent = k.max_dt ? `截至 ${k.max_dt}` : "";
    $("#usageFootnote").textContent =
      `${k.range}（北京时间）· 上次统计：${D.generated}`;
  }

  function announce(message) {
    feedback.textContent = message;
    feedback.hidden = !message;
  }

  // 看板 iframe：进入用量页且数据可用后才加载（data-src → src）；ETL 刷新后带
  // 时间戳强拉重生成文件，避免读到旧的 usage_dashboard.html。看板模板自带控制台
  // 深色主题，加载后按内容自适应高度，避免页中页滚动条。
  function dashLoad(force) {
    if (!dashFrame) return;
    dashFrame.src = force ? `${dashFrame.dataset.src}?t=${Date.now()}` : dashFrame.dataset.src;
  }
  if (dashFrame) dashFrame.onload = () => {
    let doc = null;
    try { doc = dashFrame.contentDocument; } catch { return; }
    if (!doc?.body) return;
    const fit = () => {
      const h = Math.max(doc.body.scrollHeight, doc.documentElement.scrollHeight);
      dashFrame.style.height = `${Math.max(420, h)}px`;
    };
    fit();
    dashRO?.disconnect();
    dashRO = typeof ResizeObserver === "function" ? new ResizeObserver(fit) : null;
    dashRO?.observe(doc.body);
  };

  async function refresh(runEtl) {
    if (loading || (runEtl && !summary?.permissions?.usage_refresh)) return;
    loading = true;
    refreshBtn.disabled = true;
    if (runEtl) refreshBtn.textContent = "统计中…";
    announce(runEtl ? "正在统计用量…" : "正在读取用量…");
    try {
      const result = runEtl ? await post("/api/usage/refresh", {}) : await api("/api/usage");
      if (runEtl && !result.ok) throw new Error(result.error || "没有生成新的用量数据");
      const doc = runEtl ? result.snapshot : result;
      if (!doc?.available || !doc.payload?.kpi?.requests) {
        D = null;
        $("#usageMeta").textContent = "";
        empty.textContent = doc?.available
          ? "暂无用量记录。通过网关发出请求后，可回来刷新查看。"
          : doc?.hint || "尚未生成用量数据。";
        empty.hidden = false;
        $("#usageBody").hidden = true;
      } else {
        D = doc.payload;
        empty.hidden = true;
        $("#usageBody").hidden = false;
        renderKpis();
        if (runEtl) dashLoad(true); else if (!dashFrame?.src) dashLoad();
      }
      if (runEtl) {
        const s = result.summary;
        const added = (s.new_rows || 0) + (s.gateway_new_rows || 0);
        announce(`已刷新 · 新增 ${fmtInt(added)} 条 · 共 ${fmtInt(s.total_requests)} 次请求`);
      } else {
        announce("");
      }
      loaded = true;
    } catch (e) {
      const prefix = runEtl ? "刷新未完成：" : "无法读取用量：";
      announce(prefix + e.message + (runEtl && D ? " 仍显示上一次数据。" : ""));
    } finally {
      loading = false;
      refreshBtn.disabled = false;
      refreshBtn.textContent = "刷新数据";
    }
  }
  refreshBtn.onclick = () => refresh(true);
  document.addEventListener("wb:tab", (event) => {
    if (event.detail !== card.id) return;
    if (!loaded) refresh(false);
    else if (D) renderKpis();
  });
  if (!card.hidden) refresh(false);
})();
