// Render the usage snapshot. The backend keeps CC Switch USD and gateway credits separate.
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const COLORS = ["#58a6ff", "#f28e2b", "#3fb950", "#bc8cff", "#e3b341"];
  const ACC = COLORS[0], C2 = COLORS[1], C3 = COLORS[2], C4 = COLORS[3];
  const MUTED = "#8b949e", GRID = "#30363d", FG = "#e6edf3";
  const $ = (s) => document.querySelector(s);
  const fmtMoney = (v) => v == null ? "—" : "$" + v.toFixed(v > 0 && v < 0.01 ? 4 : 2);
  const fmtCredit = (v) => v == null ? "—" : fmtInt(v) + " 点";
  const fmtInt = (v) => (v == null ? "—" : v.toLocaleString("en-US"));
  let D = null;
  let loaded = false;
  let loading = false;
  let selRange = null; // 当前穿透展示的日期区间 [起, 止]（含端点；图1柱点击为单日区间）
  let drill = { level: "year", year: "", month: "" }; // 年 → 月 → 日；年视图表示全部年份
  const tip = $("#usageTip");
  const card = $("#usageCard");
  const startInput = $("#usageStart");
  const endInput = $("#usageEnd");
  const refreshBtn = $("#usageRefreshBtn");
  const feedback = $("#usageRefreshInfo");
  const empty = $("#usageUnavailable");
  const hasUsd = () => (D.kpi.codex_requests ?? (D.kpi.cost != null)) > 0;
  const hasCredits = () => (D.kpi.gateway_requests ?? (D.kpi.credit != null)) > 0;

  function el(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function niceMax(v) {
    if (v <= 0) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
    return 10 * p;
  }
  function bindTip(e, html) {
    e.addEventListener("mousemove", (ev) => {
      tip.innerHTML = html;
      tip.style.display = "block";
      const pad = 12, r = tip.getBoundingClientRect();
      let x = ev.clientX + pad, y = ev.clientY + pad;
      if (x + r.width > innerWidth - 8) x = ev.clientX - r.width - pad;
      if (y + r.height > innerHeight - 8) y = ev.clientY - r.height - pad;
      tip.style.left = x + "px";
      tip.style.top = y + "px";
    });
    e.addEventListener("mouseleave", () => { tip.style.display = "none"; });
  }
  function frame(sel, h, mr) {
    const box = $(sel);
    box.textContent = "";
    const w = Math.max(box.clientWidth || 0, 220);
    const svg = el("svg", { viewBox: `0 0 ${w} ${h}`, height: h }, box);
    const ml = 44, mt = 10, mb = 22;
    return { svg, w, h, ml, mr: mr || 10, mt, mb, pw: w - ml - (mr || 10), ph: h - mt - mb };
  }
  function yGrid(f, y, vals, fmt) {
    vals.forEach((v) => {
      const yy = y(v);
      el("line", { x1: f.ml, x2: f.ml + f.pw, y1: yy, y2: yy, stroke: GRID, "stroke-width": 1 }, f.svg);
      el("text", { x: f.ml - 6, y: yy + 4, "text-anchor": "end", "font-size": 10.5, fill: MUTED }, f.svg).textContent = fmt(v);
    });
  }
  // 日快照已含完整连续日期轴；年/月仅在前端聚合，不新增统计口径。
  function groupPeriods(days, unit) {
    const groups = new Map();
    for (const row of days) {
      const key = unit === "year" ? row.day.slice(0, 4) : row.day.slice(0, 7);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(row);
    }
    return [...groups.entries()].map(([key, rows]) => ({
      day: rows[0].day,
      end: rows[rows.length - 1].day,
      title: unit === "year" ? `${key} 年` : `${key.slice(0, 4)} 年 ${Number(key.slice(5))} 月`,
      label: unit === "year" ? `${key}年` : `${Number(key.slice(5))}月`,
      req: rows.reduce((sum, row) => sum + row.req, 0),
      cost: Number(rows.reduce((sum, row) => sum + row.cost, 0).toFixed(4)),
      credit: Number(rows.reduce((sum, row) => sum + row.credit, 0).toFixed(4)),
      partial: rows.some((row) => row.partial),
    }));
  }
  function mainPeriods() {
    if (drill.level === "year") return groupPeriods(D.days, "year");
    const yearDays = D.days.filter((row) => row.day.startsWith(drill.year + "-"));
    if (drill.level === "month") return groupPeriods(yearDays, "month");
    return yearDays.filter((row) => row.day.startsWith(drill.month + "-"));
  }
  function showAllYears() {
    drill = { level: "year", year: "", month: "" };
    selectRange("", null);
  }
  function openYear(year) {
    const rows = D.days.filter((row) => row.day.startsWith(year + "-"));
    if (!rows.length) return;
    drill = { level: "month", year, month: "" };
    selectRange(rows[0].day, rows[rows.length - 1].day);
  }
  function openMonth(month) {
    const rows = D.days.filter((row) => row.day.startsWith(month + "-"));
    if (!rows.length) return;
    drill = { level: "day", year: month.slice(0, 4), month };
    selectRange(rows[0].day, rows[rows.length - 1].day);
  }
  function openPeriod(row) {
    if (drill.level === "year") openYear(row.day.slice(0, 4));
    else if (drill.level === "month") openMonth(row.day.slice(0, 7));
    else selectDay(selRange && selRange[0] === row.day && selRange[1] === row.day ? "" : row.day);
  }
  function renderDrillNav() {
    const nav = $("#usageDrill");
    nav.textContent = "";
    const add = (label, handler) => {
      if (nav.childNodes.length) {
        const sep = document.createElement("span"); sep.className = "sep"; sep.textContent = "›"; nav.appendChild(sep);
      }
      let node;
      if (handler) {
        node = document.createElement("button"); node.type = "button"; node.onclick = handler;
      } else {
        node = document.createElement("span"); node.className = "current"; node.setAttribute("aria-current", "true");
      }
      node.textContent = label;
      nav.appendChild(node);
    };
    if (drill.level === "year") add("全部年份", null);
    else {
      add("全部年份", showAllYears);
      add(`${drill.year} 年`, drill.level === "month" ? null : () => openYear(drill.year));
      if (drill.level === "day") {
        add(`${Number(drill.month.slice(5))} 月`, null);
        if (selRange && selRange[0] === selRange[1] && selRange[0].startsWith(drill.month + "-"))
          add(selRange[0], null);
      }
    }
    const titles = {
      year: "年度成本与请求量",
      month: `${drill.year} 年每月成本与请求量`,
      day: `${drill.year} 年 ${Number(drill.month.slice(5))} 月每日成本与请求量`,
    };
    const hints = {
      year: "点击年份进入月份",
      month: "点击月份进入每日",
      day: "点击日期查看分时段与模型明细",
    };
    $("#dailyTitle").textContent = titles[drill.level];
    $("#dailySub").textContent = `${hints[drill.level]} · 橙线：请求次数`
      + (drill.level === "day" ? " · 虚线：7 日平均" : "") + " · 浅色柱：数据可能不完整";
  }
  // KPI 卡片 + 页脚口径说明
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
  // 通用周期柱带：一根柱/年、月或日 + 可选请求线（右轴）+ 可选 MA7 虚线
  function drawDailyBand(sel, valKey, fmt, barColor, opts) {
    const days = opts.days || D.days, H = 200;
    const f = frame(sel, H, opts.reqLine ? 44 : 10), { svg, ml, mt, pw, ph } = f;
    const maxV = niceMax(Math.max(...days.map((d) => d[valKey]), 0.1));
    const yV = (v) => mt + ph - (v / maxV) * ph;
    yGrid(f, yV, Array.from({ length: 5 }, (_, i) => (maxV * i) / 4), fmt);
    if (opts.reqLine) {
      const maxR = niceMax(Math.max(...days.map((d) => d.req), 1));
      const yR = (v) => mt + ph - (v / maxR) * ph;
      Array.from({ length: 5 }, (_, i) => (maxR * i) / 4).forEach((v) => {
        el("text", { x: ml + pw + 6, y: yR(v) + 4, "font-size": 10.5, fill: MUTED }, svg).textContent = Math.round(v);
      });
      el("path", { d: days.map((d, i) => `${i ? "L" : "M"}${ml + (pw / days.length) * i + pw / days.length / 2},${yR(d.req)}`).join(""),
                   fill: "none", stroke: C2, "stroke-width": 1.6 }, svg);
    }
    el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
    const n = days.length, band = pw / n, bw = Math.min(Math.max(band * 0.72, 1.5), 72);
    const step = Math.max(1, Math.ceil(n / 10));
    days.forEach((d, i) => {
      const x = ml + band * i + (band - bw) / 2, y0 = mt + ph, v = d[valKey];
      const end = d.end || d.day, title = d.title || d.day;
      const selected = Boolean(selRange && d.day <= selRange[1] && end >= selRange[0]);
      if (v > 0) {
        const bar = el("rect", { x, y: yV(v), width: bw, height: Math.max(y0 - yV(v), 0.5),
                                 fill: barColor, rx: 1.5, "fill-opacity": d.partial ? 0.4 : 0.85,
                                 stroke: selected ? FG : "none", "stroke-width": selected ? 1.2 : 0 }, svg);
        bindTip(bar, `<b>${esc(title)}</b>${d.partial ? " · 数据不完整" : ""}${selected ? " · 已选中" : ""}<br>${opts.name} <b>${fmt(v)}</b>`);
      }
      if (i % step === 0 || i === n - 1)
        el("text", { x: x + bw / 2, y: mt + ph + 14, "text-anchor": "middle", "font-size": 10, fill: selected ? FG : MUTED }, svg).textContent = d.label;
    });
    if (opts.maKey) {
      el("path", { d: days.map((d, i) => `${i ? "L" : "M"}${ml + band * i + band / 2},${yV(d[opts.maKey])}`).join(""),
                   fill: "none", stroke: MUTED, "stroke-width": 1.5, "stroke-dasharray": "4 3" }, svg);
    }
    // 悬停列同时列出两链；点击年/月下钻，点击日打开明细。
    days.forEach((d, i) => {
      const title = d.title || d.day;
      const hit = el("rect", { x: ml + band * i, y: mt, width: band, height: ph, fill: "transparent" }, svg);
      bindTip(hit, `<b>${esc(title)}</b>${d.partial ? " · 数据不完整" : ""}<br>CC Switch <b>${fmtMoney(d.cost)}</b> · 网关 <b>${fmtCredit(d.credit)}</b><br>${fmtInt(d.req)} 次`);
      if (!d.req) return;
      const activate = () => opts.onSelect ? opts.onSelect(d) : selectDay(selRange && selRange[0] === d.day && selRange[1] === d.day ? "" : d.day);
      hit.style.cursor = "pointer";
      hit.setAttribute("tabindex", "0");
      hit.setAttribute("role", "button");
      hit.setAttribute("aria-label", `${title}，${d.req} 次，打开明细`);
      hit.addEventListener("click", activate);
      hit.addEventListener("keydown", (ev) => {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        ev.preventDefault(); activate();
      });
    });
  }
  // 通用堆叠柱带：按链取各自的 parts 数组与单位
  function drawStackBand(sel, partsKey, valKey, fmt, chainName) {
    const days = D.days, H = 200;
    const names = (D.kpi.models || []).filter((m) => m.chain === chainName).map((m) => m.model);
    const f = frame(sel, H), { svg, ml, mt, pw, ph } = f;
    const maxV = niceMax(Math.max(...days.map((d) => d[valKey]), 0.1));
    const yV = (v) => mt + ph - (v / maxV) * ph;
    yGrid(f, yV, Array.from({ length: 5 }, (_, i) => (maxV * i) / 4), fmt);
    el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
    const n = days.length, band = pw / n, bw = Math.max(band * 0.72, 1.5);
    const step = Math.max(1, Math.ceil(n / 10));
    days.forEach((d, i) => {
      const x = ml + band * i + (band - bw) / 2;
      let acc = 0;
      const segs = (d[partsKey] || []).map((p, j) => ({ ...p, j })).filter((p) => p[valKey] > 0);
      segs.forEach((p) => {
        const y1 = yV(acc), y2 = yV(acc + p[valKey]);
        const ci = names.indexOf(p.model) >= 0 ? names.indexOf(p.model) : p.j % 5;
        const r = el("rect", { x, y: y2, width: bw, height: Math.max(y1 - y2, 0.4), fill: COLORS[ci % 5],
                               "fill-opacity": d.partial ? 0.45 : 0.9 }, svg);
        bindTip(r, `<b>${esc(d.day)}</b><br>${esc(p.model)}: ${fmt(p[valKey])}`);
        acc += p[valKey];
      });
      if (acc > 0) {
        const hit = el("rect", { x: ml + band * i, y: mt, width: band, height: ph, fill: "transparent" }, svg);
        bindTip(hit, `<b>${esc(d.day)}</b>${d.partial ? " · 数据不完整" : ""}<br>合计 <b>${fmt(acc)}</b><br>` +
          segs.map((p) => `${esc(p.model)} ${fmt(p[valKey])}`).join("<br>"));
      }
      if (i % step === 0 || i === n - 1)
        el("text", { x: x + bw / 2, y: mt + ph + 14, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg).textContent = d.label;
    });
  }
  // 图1: 年 → 月 → 日穿透；年/月聚合日数据，日视图保留 MA7，选区联动下方明细。
  function renderDaily() {
    renderDrillNav();
    const usd = hasUsd(), credits = hasCredits(), days = mainPeriods();
    const daily = drill.level === "day";
    $("#dailyUsdLabel").hidden = $("#chDaily").hidden = !usd;
    $("#dailyCreditLabel").hidden = $("#chDailyG").hidden = !credits;
    if (usd) drawDailyBand("#chDaily", "cost", fmtMoney, ACC,
      { days, reqLine: true, maKey: daily ? "ma7" : null, name: "CC Switch", onSelect: openPeriod });
    if (credits) drawDailyBand("#chDailyG", "credit", fmtCredit, C4,
      { days, reqLine: !usd, maKey: daily ? "ma7g" : null, name: "网关", onSelect: openPeriod });
  }
  // ---- 穿透：选区分时段柱 + 按模型明细表（数据来自快照 day_detail） ----
  const WD_ZH = ["日", "一", "二", "三", "四", "五", "六"];
  function selectRange(s, e) {
    selRange = e ? [s, e] : null;
    startInput.value = s || "";
    endInput.value = e || "";
    $("#usageDetail").hidden = !selRange;
    tip.style.display = "none";
    renderDaily();
    if (selRange) drawDetail(selRange[0], selRange[1]);
  }
  function selectDay(day) { selectRange(day, day); } // 图1柱点击：单日穿透
  // 单链分时柱：hours = [[时, 本单位成本, 次数], ...]（稀疏）
  function drawDetailHour(sel, hours, fmt, color) {
    const f = frame(sel, 150), { svg, ml, mt, pw, ph } = f;
    const vals = (hours || []).map((h) => h[1]);
    const maxV = niceMax(Math.max(...vals, 0.1));
    const yV = (v) => mt + ph - (v / maxV) * ph;
    yGrid(f, yV, Array.from({ length: 3 }, (_, i) => (maxV * i) / 2), fmt);
    el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
    const bw = (pw / 24) * 0.66;
    for (let h = 0; h < 24; h++) {
      if (h % 2 === 0)
        el("text", { x: ml + (pw / 24) * h + pw / 48, y: mt + ph + 14, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg).textContent = String(h).padStart(2, "0");
      const row = (hours || []).find((r) => r[0] === h);
      if (!row) continue;
      const r = el("rect", { x: ml + (pw / 24) * h + (pw / 24 - bw) / 2, y: yV(row[1]), width: bw,
                             height: Math.max(mt + ph - yV(row[1]), 0.5), fill: color, rx: 1.5, "fill-opacity": 0.85 }, svg);
      bindTip(r, `<b>${String(h).padStart(2, "0")}:00–${String(h).padStart(2, "0")}:59</b><br><b>${fmt(row[1])}</b> · ${fmtInt(row[2])} 次`);
    }
    if (!(hours || []).length)
      el("text", { x: ml + pw / 2, y: mt + ph / 2, "text-anchor": "middle", "font-size": 11, fill: MUTED }, svg).textContent = "该链当日无请求";
  }
  // 单链按模型表：rows = [[模型, 本单位成本, 次数], ...]（按本单位成本降序）
  function fillDetailTable(sel, rows, fmt) {
    const tb = $(sel);
    tb.textContent = "";
    const mk = (tag, txt, cls) => { const c = document.createElement(tag); c.textContent = txt; if (cls) c.className = cls; return c; };
    const head = tb.insertRow();
    ["模型", "成本", "次数"].forEach((t, i) => { const th = document.createElement("th"); th.textContent = t; if (i === 0) th.style.textAlign = "left"; head.appendChild(th); });
    if (!(rows || []).length) {
      const tr = tb.insertRow(); const td = mk("td", "无请求"); td.colSpan = 3; tr.appendChild(td);
      return;
    }
    rows.forEach(([model, val, req]) => {
      const tr = tb.insertRow();
      const tdM = mk("td", model); tdM.className = "usage-model";
      tr.append(tdM, mk("td", fmt(val)), mk("td", fmtInt(req)));
    });
    const tot = tb.insertRow(); tot.className = "total";
    const sumV = rows.reduce((a, r) => a + r[1], 0), sumR = rows.reduce((a, r) => a + r[2], 0);
    tot.append(mk("td", "合计"), mk("td", fmt(sumV)), mk("td", fmtInt(sumR)));
  }
  function drawDetail(s, e) {
    // 区间聚合：把 [s, e] 内每天的分时段与按模型数据累加成一份明细
    const inRange = Object.keys(D.day_detail || {}).filter((d) => d >= s && d <= e);
    const chainDet = (chain) => {
      const hours = Array.from({ length: 24 }, () => [0, 0]);
      const models = new Map();
      for (const d of inRange) {
        const det = D.day_detail[d];
        for (const [h, val, req] of det.hours?.[chain] || []) { hours[h][0] += val; hours[h][1] += req; }
        for (const [model, val, req] of det.models?.[chain] || []) {
          const acc = models.get(model) || [0, 0];
          acc[0] += val; acc[1] += req;
          models.set(model, acc);
        }
      }
      return {
        hours: hours.map(([val, req], h) => [h, val, req]).filter((r) => r[2] > 0),
        models: [...models.entries()].map(([model, [val, req]]) => [model, val, req]).sort((a, b) => b[1] - a[1]),
      };
    };
    const byChain = { codex: chainDet("codex"), gateway: chainDet("gateway") };
    const det = { hours: { codex: byChain.codex.hours, gateway: byChain.gateway.hours },
                  models: { codex: byChain.codex.models, gateway: byChain.gateway.models } };
    const oneDay = s === e;
    const dt = new Date(s + "T12:00:00+08:00");
    $("#detailTitle").textContent = oneDay
      ? `${s}（周${WD_ZH[dt.getUTCDay()]}）分时段与模型明细 · 北京时间`
      : `${s} ~ ${e} 分时段与模型明细 · 北京时间`;
    $("#detailSub").textContent = oneDay ? "这份快照没有当日明细，请刷新数据。" : "这份快照没有所选区间的明细，请刷新数据。";
    const usd = Boolean(det?.models?.codex?.length);
    const credits = Boolean(det?.models?.gateway?.length);
    $("#detailSub").hidden = usd || credits;
    $("#detailUsd").hidden = !usd;
    $("#detailCredit").hidden = !credits;
    if (usd) {
      drawDetailHour("#chDetailC", det.hours?.codex, fmtMoney, ACC);
      fillDetailTable("#tbDetailC", det.models.codex, fmtMoney);
    }
    if (credits) {
      drawDetailHour("#chDetailG", det.hours?.gateway, fmtCredit, C4);
      fillDetailTable("#tbDetailG", det.models.gateway, fmtCredit);
    }
  }
  // 图2: 模型堆叠双带，图例按链分组
  function renderModel() {
    const lg = $("#modelLegend");
    const models = D.kpi.models || [];
    lg.textContent = "";
    for (const [chain, label] of [["codex", "CC Switch（美元）"], ["gateway", "WorkBuddy 网关（点数）"]]) {
      const names = models.filter((m) => m.chain === chain).map((m) => m.model);
      if (!names.length) continue;
      const tag = document.createElement("b");
      tag.textContent = label + "：";
      lg.appendChild(tag);
      names.forEach((m, i) => {
        const span = document.createElement("span");
        const dot = document.createElement("i");
        dot.style.background = COLORS[i % 5];
        span.append(dot, document.createTextNode(m));
        lg.appendChild(span);
      });
    }
    $("#chModel").hidden = !hasUsd();
    $("#chModelG").hidden = !hasCredits();
    if (hasUsd()) drawStackBand("#chModel", "parts", "cost", fmtMoney, "codex");
    if (hasCredits()) drawStackBand("#chModelG", "credit_parts", "credit", fmtCredit, "gateway");
  }
  // 图3: 时段分布双带
  function renderHour() {
    function band(sel, valKey, fmt, color, reqLine) {
      const hs = D.hourly, H = 200;
      const f = frame(sel, H, reqLine ? 44 : 10), { svg, ml, mt, pw, ph } = f;
      const maxV = niceMax(Math.max(...hs.map((h) => h[valKey]), 0.1));
      const yV = (v) => mt + ph - (v / maxV) * ph;
      yGrid(f, yV, Array.from({ length: 5 }, (_, i) => (maxV * i) / 4), fmt);
      if (reqLine) {
        const maxR = niceMax(Math.max(...hs.map((h) => h.req), 1));
        const yR = (v) => mt + ph - (v / maxR) * ph;
        Array.from({ length: 5 }, (_, i) => (maxR * i) / 4).forEach((v) =>
          el("text", { x: ml + pw + 6, y: yR(v) + 4, "font-size": 10.5, fill: MUTED }, svg).textContent = Math.round(v));
        el("path", { d: hs.map((h, i) => `${i ? "L" : "M"}${ml + (pw / 24) * i + pw / 48},${yR(h.req)}`).join(""),
                     fill: "none", stroke: C2, "stroke-width": 1.6 }, svg);
      }
      el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
      const bw = (pw / 24) * 0.66;
      hs.forEach((h, i) => {
        const x = ml + (pw / 24) * i + (pw / 24 - bw) / 2;
        if (h[valKey] > 0) {
          const r = el("rect", { x, y: yV(h[valKey]), width: bw, height: mt + ph - yV(h[valKey]), fill: color, rx: 1.5, "fill-opacity": 0.85 }, svg);
          bindTip(r, `<b>${String(h.hour).padStart(2, "0")}:00–${String(h.hour).padStart(2, "0")}:59</b><br>CC Switch <b>${fmtMoney(h.cost)}</b> · 网关 <b>${fmtCredit(h.credit)}</b> · ${fmtInt(h.req)} 次`);
        }
        if (i % 2 === 0)
          el("text", { x: x + bw / 2, y: mt + ph + 14, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg).textContent = String(h.hour).padStart(2, "0");
      });
      hs.forEach((h, i) => {
        const hit = el("rect", { x: ml + (pw / 24) * i, y: mt, width: pw / 24, height: ph, fill: "transparent" }, svg);
        bindTip(hit, `<b>${String(h.hour).padStart(2, "0")}:00 时段（全程）</b><br>CC Switch <b>${fmtMoney(h.cost)}</b> · 网关 <b>${fmtCredit(h.credit)}</b><br>${fmtInt(h.req)} 次`);
      });
    }
    $("#chHour").hidden = !hasUsd();
    $("#chHourG").hidden = !hasCredits();
    if (hasUsd()) band("#chHour", "cost", fmtMoney, ACC, true);
    if (hasCredits()) band("#chHourG", "credit", fmtCredit, C4, !hasUsd());
  }
  // 图4: 星期×时段热力图（颜色=请求次数，两链成本单位不同不能混着上色；rows=[次数,美元,点数]）
  function renderHeat() {
    const rows = D.wh, rowH = 26, top = 22, legendH = 58, totalW = 46;
    // 统计期间: 行 = 星期几, 聚合自 days 覆盖的日期; ≤7 天时每星期几至多出现一次, 行标直接带日期
    const days = D.days || [], N = days.length;
    const cn = (ds) => `${+ds.slice(5, 7)}月${+ds.slice(8, 10)}日`;
    const rangeCn = N ? `${cn(days[0].day)}–${cn(days[N - 1].day)}` : "";
    const wdDate = {};
    days.forEach((d) => {
      const dt = d.day, wd = new Date(Date.UTC(+dt.slice(0, 4), +dt.slice(5, 7) - 1, +dt.slice(8, 10))).getUTCDay();
      if (!(wd in wdDate)) wdDate[wd] = dt.slice(5).replace("-", "/");
    });
    const showDates = N > 0 && N <= 7, WDN = [1, 2, 3, 4, 5, 6, 0]; // wh 行序 = 周一..周日 → getDay 值
    const box = $("#chHeat"); box.textContent = "";
    const w = Math.max(box.clientWidth || 0, 320), H = top + rows.length * rowH + legendH;
    const svg = el("svg", { viewBox: `0 0 ${w} ${H}`, height: H }, box);
    const ml = showDates ? 96 : 44, mr = 10, pw = w - ml - mr, gw = pw - totalW;
    const cw = gw / 24, ch = rowH;
    const cells = rows.flatMap((r) => r.rows[0]);
    const maxV = Math.max(...cells, 0.01);
    const totReq = cells.reduce((a, b) => a + b, 0);
    const hh = (n) => String(n).padStart(2, "0");
    const tipHtml = (wd, hi, v, usd, cred) =>
      `<b>${esc(wd)} ${hh(hi)}:00–${hh(hi)}:59</b>${showDates ? "" : `（统计 ${rangeCn} 期间所有该星期几）`}<br>请求 <b>${fmtInt(v)}</b> 次${totReq > 0 ? ` · 占全程 <b>${((v / totReq) * 100).toFixed(1)}%</b>` : ""}<br>CC Switch ${fmtMoney(usd)} · 网关 ${fmtCredit(cred)}`;
    // 顶部小时刻度(每2小时) + 右侧合计列表头
    for (let h = 0; h < 24; h += 2)
      el("text", { x: ml + cw * h + cw / 2, y: 8, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg)
        .textContent = hh(h);
    el("text", { x: ml + gw + totalW / 2, y: 8, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg).textContent = "合计";
    // 图例渐变 (0 → 全程最大格)
    const grad = el("linearGradient", { id: "heatGrad", x1: 0, y1: 0, x2: 1, y2: 0 }, el("defs", {}, svg));
    el("stop", { offset: "0", "stop-color": ACC, "stop-opacity": 0.1 }, grad);
    el("stop", { offset: "1", "stop-color": ACC, "stop-opacity": 1 }, grad);
    rows.forEach((r, ri) => {
      const y = top + ch * ri;
      const lbl = r.wd + (showDates && wdDate[WDN[ri]] ? " " + wdDate[WDN[ri]] : "");
      r.lbl = lbl;
      const dayReq = r.rows[0].reduce((a, b) => a + b, 0);
      const dayUsd = r.rows[1].reduce((a, b) => a + b, 0);
      const dayCred = r.rows[2].reduce((a, b) => a + b, 0);
      el("text", { x: ml - 8, y: y + ch / 2 + 4, "text-anchor": "end", "font-size": 11, fill: MUTED }, svg).textContent = lbl;
      r.rows[0].forEach((v, hi) => {
        const t = v / maxV;
        const c = el("rect", { x: ml + cw * hi + 1, y: y + 1.5, width: cw - 2, height: ch - 3,
                               fill: ACC, rx: 2.5, "fill-opacity": v > 0 ? 0.1 + 0.9 * t : 0.05,
                               stroke: v > 0 ? "none" : GRID, "stroke-width": 0.5 }, svg);
        if (v > 0 && cw >= 22) // 格子够宽才画数字; 深色格用白字
          el("text", { x: ml + cw * hi + cw / 2, y: y + ch / 2 + 3.5, "text-anchor": "middle", "font-size": 9, "font-weight": 600,
                       fill: t > 0.55 ? "#fff" : FG }, svg)
            .textContent = v >= 1000 ? (v / 1000).toFixed(1).replace(/\.0$/, "") + "k" : v;
        bindTip(c, tipHtml(lbl, hi, v, r.rows[1][hi], r.rows[2][hi]));
      });
      el("text", { x: ml + gw + totalW / 2, y: y + ch / 2 + 4, "text-anchor": "middle", "font-size": 11, "font-weight": 600, fill: FG }, svg)
        .textContent = fmtInt(dayReq);
      bindTip(el("rect", { x: ml + gw + 2, y, width: totalW - 4, height: ch, fill: "transparent" }, svg),
        `<b>${esc(lbl)} 全天合计(全程)</b>${showDates ? "" : ` · 统计 ${rangeCn}`}<br><b>${fmtInt(dayReq)}</b> 次${totReq > 0 ? ` · 占全程 <b>${((dayReq / totReq) * 100).toFixed(1)}%</b>` : ""}<br>CC Switch ${fmtMoney(dayUsd)} · 网关 ${fmtCredit(dayCred)}`);
    });
    // 最忙格子白框描边 (前景色, 深色块上可见)
    const pk = maxV > 0.01 ? cells.indexOf(maxV) : -1;
    if (pk >= 0) {
      const pr = rows[Math.floor(pk / 24)], phi = pk % 24;
      bindTip(el("rect", { x: ml + cw * phi + 1, y: top + ch * Math.floor(pk / 24) + 1.5, width: cw - 2, height: ch - 3,
                           fill: "none", stroke: FG, "stroke-width": 1.2, rx: 2.5 }, svg),
        tipHtml(pr.lbl, phi, maxV, pr.rows[1][phi], pr.rows[2][phi]));
    }
    el("line", { x1: ml + gw + 1, x2: ml + gw + 1, y1: top, y2: top + rows.length * ch, stroke: GRID, "stroke-width": 1 }, svg);
    // 底部颜色图例 + 统计期间 + 读图说明 (明确星期行聚合自哪段日期)
    const ly = top + rows.length * ch + 10, lw = 160;
    el("rect", { x: ml, y: ly, width: lw, height: 9, fill: "url(#heatGrad)", rx: 2 }, svg);
    el("text", { x: ml, y: ly + 20, "font-size": 10, fill: MUTED }, svg).textContent = "0 次";
    el("text", { x: ml + lw / 2, y: ly + 20, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg)
      .textContent = "约" + fmtInt(Math.round(maxV / 2)) + " 次";
    el("text", { x: ml + lw, y: ly + 20, "text-anchor": "end", "font-size": 10, fill: MUTED }, svg)
      .textContent = "最深 " + fmtInt(Math.round(maxV)) + " 次";
    el("text", { x: ml, y: ly + 36, "font-size": 10, fill: FG }, svg)
      .textContent = N ? `统计期间 ${rangeCn}${N > 7 ? `（共 ${N} 天，每行 = 期间内该星期几合计）` : `（共 ${N} 天）`}` : "暂无数据";
    el("text", { x: ml, y: ly + 50, "font-size": 10, fill: MUTED }, svg)
      .textContent = "每列 = 1 小时 · 空格 = 0 次 · 白框 = 最忙时段" + (showDates ? " · 行尾日期 = 该星期几当天" : "");
    const sub = $("#heatSub");
    if (sub && rangeCn)
      sub.textContent = `统计期间 ${rangeCn}${N > 7 ? `（共 ${N} 天，每行 = 期间内该星期几合计）` : `（共 ${N} 天）`}；每格 = 星期几 × 小时（北京时间），颜色越深次数越多，白框 = 最忙时段；悬停看该格占比与两种成本，右侧为当天合计`;
  }
  // 图5: 缓存命中率（两链合并）
  function renderCache() {
    const days = D.days.filter((d) => d.cache_rate != null), H = 200;
    const f = frame("#chCache", H), { svg, ml, mt, pw, ph } = f;
    const y = (v) => mt + ph - (v / 100) * ph;
    yGrid(f, y, [0, 25, 50, 75, 100], (v) => v + "%");
    el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
    const avg = D.kpi.cache_rate ?? 0;
    el("line", { x1: ml, x2: ml + pw, y1: y(avg), y2: y(avg), stroke: ACC, "stroke-width": 1, "stroke-dasharray": "5 3" }, svg);
    el("text", { x: ml + pw - 4, y: y(avg) - 4, "text-anchor": "end", "font-size": 10.5, fill: ACC }, svg).textContent = "全程 " + avg + "%";
    const n = days.length, band = pw / Math.max(n, 1);
    const step = Math.max(1, Math.ceil(n / 10));
    el("path", { d: days.map((d, i) => `${i ? "L" : "M"}${ml + band * i + band / 2},${y(d.cache_rate)}`).join(""),
                 fill: "none", stroke: C3, "stroke-width": 1.8 }, svg);
    days.forEach((d, i) => {
      const cx = ml + band * i + band / 2, cy = y(d.cache_rate);
      const dot = el("circle", { cx, cy, r: 3, fill: C3, "fill-opacity": 0 }, svg);
      const hit = el("rect", { x: ml + band * i, y: mt, width: band, height: ph, fill: "transparent" }, svg);
      bindTip(hit, `<b>${esc(d.day)}</b><br>缓存命中率 <b>${fmtInt(d.cache_rate)}%</b>`);
      dot.addEventListener("mouseenter", () => dot.setAttribute("fill-opacity", 1));
      dot.addEventListener("mouseleave", () => dot.setAttribute("fill-opacity", 0));
      if (i % step === 0 || i === n - 1)
        el("text", { x: cx, y: mt + ph + 14, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg).textContent = d.label;
    });
  }
  function renderAll() {
    renderKpis(); renderDaily(); renderModel(); renderHour(); renderHeat(); renderCache();
    if (selRange && !$("#usageDetail").hidden) drawDetail(selRange[0], selRange[1]); // resize 后重画穿透图
  }
  function announce(message) {
    feedback.textContent = message;
    feedback.hidden = !message;
  }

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
        const days = D.days.filter(day => day.req).map(day => day.day).sort();
        for (const inp of [startInput, endInput]) { inp.min = days[0] || ""; inp.max = days[days.length - 1] || ""; }
        const drillPrefix = drill.level === "month" ? drill.year : drill.level === "day" ? drill.month : "";
        if (drillPrefix && !days.some(day => day.startsWith(drillPrefix))) {
          drill = { level: "year", year: "", month: "" };
          selRange = null;
        }
        if (selRange && !(selRange[0] >= days[0] && selRange[1] <= days[days.length - 1])) selRange = null; // 区间端点已不在快照内则收起
        if (selRange) { startInput.value = selRange[0]; endInput.value = selRange[1]; }
        else { startInput.value = endInput.value = ""; }
        $("#usageDetail").hidden = !selRange;
        empty.hidden = true;
        $("#usageBody").hidden = false;
        renderAll();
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
  function onRangeChange() {
    const s = startInput.value, e = endInput.value;
    if (!s && !e) return selectRange("", null); // 两端都清空 = 收起明细
    if (!s || !e) return; // 只选了一端，等另一端选完
    selectRange(s <= e ? s : e, s <= e ? e : s); // 起止颠倒时自动交换
  }
  startInput.onchange = endInput.onchange = onRangeChange;
  $("#usageDetailClose").onclick = () => { selectRange("", null); startInput.focus(); };
  refreshBtn.onclick = () => refresh(true);
  document.addEventListener("wb:tab", (event) => {
    if (event.detail !== card.id) return;
    if (!loaded) refresh(false);
    else if (D) renderAll();
  });
  if (!card.hidden) refresh(false);
  let rt;
  addEventListener("resize", () => {
    clearTimeout(rt);
    if (D && !card.hidden) rt = setTimeout(() => {
      if (D && !card.hidden) renderAll();
    }, 150);
  });
})();
