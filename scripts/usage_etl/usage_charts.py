#!/usr/bin/env python3
"""behavior_ledger 用量看板: 从 ~/.hermes/behavior_ledger.db 生成自包含 HTML 图表。

v2 双链口径 (两条转发链, 成本单位不同, 不混算):
- codex 链 (WorkBuddy CLI → CC Switch 代理): 成本 = total_cost_usd (美元)
- gateway 链 (各客户端 → 本地网关 8317 /v1): 成本 = cost_credit (credits 点数)
请求次数 / token / 旧口径缓存指标 / 时段模式 = 两链合并; 成本一律按链分带展示。

设计原则:
- 只读账本 (mode=ro), 指标口径全部在本脚本内, 不改视图、不回写底账。
- 输出零依赖 HTML (内联 JS+SVG, 无 CDN), 双击可开, 也可进 Hermes ::preview。
- 所有时区统一 UTC+8, 与 ETL 口径一致 (date/strftime + 'unixepoch' + '+8 hours')。

v3 (2026-12-01, 依第一阶段审查报告改造):
- 缺失≠零: 网关链 11-19 接入前不画零值柱/零值均线, 虚竖线标注接入日 (GOAL 原则10)。
- 热力图按星期出现次数归一(日均), 消除各星期天数差 (基准率/分母思维, 02-gut)。
- KPI 卡披露周环比(近7天 vs 前7天); 每日图白框标注全程最高 3 天 (GOAL 原则6/7)。
- 新增失败率/延迟诊断小节 (复用已采集的 status_code/error_message/latency_ms/first_token_ms)。
- 旧口径缓存指标分链披露; CSS 变量带 fallback, 脱离 Hermes 主题独立打开也可读。
- payload 对控制台 usage.js 只增不改字段, 保持兼容。

用法: python3 usage_charts.py [--db PATH] [--out PATH] [--json PATH]  (stdout 输出一行 JSON 摘要)
输出: ~/.hermes/reports/usage_dashboard.html
"""
import argparse
import datetime
import json
import os
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

DB = os.path.expanduser("~/.hermes/behavior_ledger.db")
OUT = os.path.expanduser("~/.hermes/reports/usage_dashboard.html")
TZ = "'unixepoch', '+8 hours'"
BJ = datetime.timezone(datetime.timedelta(hours=8))

WD_ZH = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 0: "周日"}


def q(db, sql, args=()):
    return db.execute(sql, args).fetchall()


def load(db):
    tz = TZ
    # KPI 总览 (两链合并, 成本按链拆开)
    (n_req, cost, credit, in_tok, out_tok, cache_tok, max_ts) = q(db, f"""
        SELECT COUNT(*), ROUND(SUM(total_cost_usd), 4), ROUND(SUM(cost_credit), 4),
               SUM(input_tokens), SUM(output_tokens), SUM(cache_read_tokens),
               MAX(created_ts) FROM requests""")[0]
    (codex_req, gw_req) = q(db, """
        SELECT SUM(chain='codex'), SUM(chain='gateway') FROM requests""")[0]
    # 模型构成按链分组: cost 字段按链取对应单位 (codex=美元, gateway=点数)
    # 模型名取 resolved_model 优先 (auto 实际解析到的上游模型, 网关链新数据), 缺失回退请求模型
    models = []
    for chain, model, req, usd, credit_ in q(db, f"""
            SELECT chain, COALESCE(NULLIF(resolved_model, ''), model) AS model, COUNT(*),
                   COALESCE(ROUND(SUM(total_cost_usd), 2), 0),
                   COALESCE(ROUND(SUM(cost_credit), 1), 0)
            FROM requests GROUP BY chain, COALESCE(NULLIF(resolved_model, ''), model)"""):
        models.append({"model": model, "chain": chain, "req": req,
                       "cost": usd if chain == "codex" else credit_})

    # 按天 × 链 × 模型 (成本构成): 模型名同 KPI, resolved_model 优先
    dm = q(db, f"""
        SELECT date(created_ts, {tz}) AS day, chain,
               COALESCE(NULLIF(resolved_model, ''), model) AS model, COUNT(*) AS req,
               COALESCE(SUM(total_cost_usd), 0) AS usd,
               COALESCE(SUM(cost_credit), 0) AS credit
        FROM requests GROUP BY day, chain, COALESCE(NULLIF(resolved_model, ''), model) ORDER BY day""")
    # 按天 token (旧口径缓存指标, 两链合并)
    dt = q(db, f"""
        SELECT date(created_ts, {tz}) AS day,
               COALESCE(SUM(input_tokens), 0) AS in_tok, COALESCE(SUM(cache_read_tokens), 0) AS cache_tok
        FROM requests GROUP BY day ORDER BY day""")

    # 时段 (0-23) 全程汇总: (请求数, 美元, 点数)
    hourly = {r[0]: (r[1], r[2], r[3]) for r in q(db, f"""
        SELECT strftime('%H', created_ts, {tz}) AS hour, COUNT(*),
               COALESCE(ROUND(SUM(total_cost_usd), 4), 0),
               COALESCE(ROUND(SUM(cost_credit), 4), 0)
        FROM requests GROUP BY hour""")}

    # 星期 × 时段 矩阵: (请求数, 美元, 点数) — 热度按请求数 (单位无关)
    wh = {}
    for wd, hh, req, usd, credit_ in q(db, f"""
            SELECT strftime('%w', created_ts, {tz}) AS wd,
                   strftime('%H', created_ts, {tz}) AS hh, COUNT(*),
                   COALESCE(SUM(total_cost_usd), 0),
                   COALESCE(SUM(cost_credit), 0)
            FROM requests GROUP BY wd, hh"""):
        wh[(int(wd), int(hh))] = (req, usd, credit_)

    # 按天 × 链 诊断: 失败数(HTTP≥400 或带错误记录, 含 incomplete) / 平均延迟 / 平均首token时间
    diag = {}
    for d, chain, err, lat, ttft in q(db, f"""
            SELECT date(created_ts, {tz}) AS day, chain,
                   COALESCE(SUM(status_code >= 400
                                OR (error_message IS NOT NULL AND error_message != '')), 0),
                   ROUND(AVG(NULLIF(latency_ms, 0)), 0),
                   ROUND(AVG(NULLIF(first_token_ms, 0)), 0)
            FROM requests GROUP BY day, chain"""):
        diag.setdefault(d, {})[chain] = {"err": int(err or 0), "lat": lat, "ttft": ttft}

    # 分链旧口径缓存指标: 两链提示词结构不同, 合并值单独看会掩盖结构差异
    chain_cache = {}
    for chain, ct, it in q(db, """
            SELECT chain, COALESCE(SUM(cache_read_tokens), 0),
                   COALESCE(SUM(input_tokens), 0) FROM requests GROUP BY chain"""):
        chain_cache[chain] = round(100.0 * ct / (ct + it), 1) if (ct + it) else None

    # 按天 × 链 × 时段: 控制台「点击日期柱 → 当天分时段明细」的数据源
    day_hour = {}
    for d, chain, hh, req, usd, credit_ in q(db, f"""
            SELECT date(created_ts, {tz}) AS day, chain,
                   strftime('%H', created_ts, {tz}) AS hh, COUNT(*),
                   COALESCE(ROUND(SUM(total_cost_usd), 4), 0),
                   COALESCE(ROUND(SUM(cost_credit), 4), 0)
            FROM requests GROUP BY day, chain, hh"""):
        day_hour.setdefault(d, {"codex": [], "gateway": []})[chain].append(
            (int(hh), req, usd, credit_))

    import token_usage
    return {
        "token_usage": token_usage.load(db),
        "kpi": {"requests": n_req, "codex_requests": codex_req or 0,
                "gateway_requests": gw_req or 0, "cost": cost, "credit": credit,
                "in_tok": in_tok, "out_tok": out_tok, "cache_tok": cache_tok,
                "max_ts": max_ts, "models": models, "chain_cache": chain_cache},
        "diag": diag,
        "day_model": [dict(day=d, chain=c, model=m, req=r, usd=u, credit=cr)
                      for d, c, m, r, u, cr in dm],
        "day_hour": day_hour,
        "day_tok": [dict(day=d, in_tok=i, cache_tok=c) for d, i, c in dt],
        "hourly": hourly,
        "wh": {f"{wd},{hh:02d}": v for (wd, hh), v in wh.items()},
    }


def build_payload(raw):
    """补零成连续序列, 预计算均线/命中率, 输出图表直接可用的 JSON。

    days[i]: cost=WorkBuddy链美元, credit=网关链点数, parts/credit_parts 各自按本单位排序。
    wh rows: [请求数24, 美元24, 点数24] — 热度用请求数 (两链成本单位不同, 不能混着上色)。
    """
    import token_usage
    kpi = dict(raw["kpi"])
    max_dt = datetime.datetime.fromtimestamp(kpi["max_ts"], BJ) if kpi["max_ts"] is not None else None
    last_day = max_dt.date() if max_dt else None

    # 网关链首日: 接入前的日期是「未采集」而非「零用量」, 图表不得按零值展示
    gw_days = [r["day"] for r in raw["day_model"] if r["chain"] == "gateway"]
    gw_start = min(gw_days) if gw_days else None

    # --- 连续日期轴 (缺数据日补零) ---
    dm = {}
    for r in raw["day_model"]:
        dm.setdefault(r["day"], []).append(r)
    tok = {r["day"]: r for r in raw["day_tok"]}
    days = []
    d = datetime.date.fromisoformat(min(dm)) if dm else None
    while d is not None and d <= last_day:
        ds = d.isoformat()
        rows = dm.get(ds, [])
        parts = sorted((r for r in rows if r["chain"] == "codex"), key=lambda r: -r["usd"])
        credit_parts = sorted((r for r in rows if r["chain"] == "gateway"), key=lambda r: -r["credit"])
        cost = round(sum(r["usd"] for r in parts), 4)
        credit = round(sum(r["credit"] for r in credit_parts), 4)
        req = sum(r["req"] for r in rows)
        t = tok.get(ds)
        cache_rate = round(100.0 * t["cache_tok"] / (t["cache_tok"] + t["in_tok"]), 1) if t and (t["cache_tok"] + t["in_tok"]) > 0 else None
        dg = raw["diag"].get(ds, {})
        cx_d, gw_d = dg.get("codex", {}), dg.get("gateway", {})
        days.append({"day": ds, "label": ds[5:], "cost": cost, "credit": credit, "req": req,
                     "parts": [{"model": r["model"], "cost": round(r["usd"], 4)} for r in parts],
                     "credit_parts": [{"model": r["model"], "credit": round(r["credit"], 4)} for r in credit_parts],
                     "cache_rate": cache_rate,
                     "err": cx_d.get("err", 0) + gw_d.get("err", 0),
                     "err_codex": cx_d.get("err", 0), "err_gw": gw_d.get("err", 0),
                     "lat_codex": cx_d.get("lat"), "lat_gw": gw_d.get("lat"),
                     "ttft_codex": cx_d.get("ttft"), "ttft_gw": gw_d.get("ttft"),
                     "partial": bool(d == last_day and max_dt.hour < 23)})
        d += datetime.timedelta(days=1)

    # 7 日移动平均 (窗口不足 7 时用现有天数) — 美元 ma7 / 点数 ma7g
    # ma7g 窗口不含网关接入前日期 (那些是「未采集」不是 0), 接入日前为 null
    for key, out in (("cost", "ma7"), ("credit", "ma7g")):
        for i, e in enumerate(days):
            win = [x[key] for x in days[max(0, i - 6):i + 1]
                   if not (key == "credit" and gw_start and x["day"] < gw_start)]
            if key == "credit" and gw_start and e["day"] < gw_start:
                e[out] = None
            else:
                e[out] = round(sum(win) / len(win), 4) if win else None

    # --- 时段 0-23 补零 ---
    hourly = [{"hour": h, "req": raw["hourly"].get(f"{h:02d}", (0, 0, 0))[0],
               "cost": raw["hourly"].get(f"{h:02d}", (0, 0, 0))[1],
               "credit": raw["hourly"].get(f"{h:02d}", (0, 0, 0))[2]} for h in range(24)]

    # --- 星期×时段: 行=周一..周日, 列=0..23, rows=[请求数, 美元, 点数] ---
    # n = 该星期几在覆盖区间内出现次数(日历口径, 含零请求日): 行合计的分母, 前端按它做日均归一
    order = [1, 2, 3, 4, 5, 6, 0]
    wd_occ = Counter()
    if days and last_day is not None:
        dd = datetime.date.fromisoformat(days[0]["day"])
        while dd <= last_day:
            wd_occ[(dd.weekday() + 1) % 7] += 1  # 对齐 strftime('%w') 口径: 0=周日
            dd += datetime.timedelta(days=1)
    wh = [{"wd": WD_ZH[wd], "n": wd_occ.get(wd, 0),
           "rows": [[raw["wh"].get(f"{wd},{hh:02d}", (0, 0, 0))[i] for hh in range(24)]
                    for i in range(3)]}
          for wd in order]

    # --- 按日明细: 控制台「点击日期柱」穿透用 (分时段 + 按模型, 按链分开, 单位互不混算) ---
    # hours[chain] = [[时, 成本(本单位), 次数], ...] 仅含有时段有数据的项 (稀疏, 省体积)
    # models[chain] = [[模型, 成本(本单位), 次数], ...] 按本单位成本降序
    day_detail = {}
    for ds, rows in dm.items():
        det = {"hours": {}, "models": {}}
        for chain, idx in (("codex", 2), ("gateway", 3)):
            hrs = sorted(raw["day_hour"].get(ds, {}).get(chain, []))
            if hrs:
                # 元组 = (时, 次数, 美元, 点数); 只保留有量的小时 (稀疏)
                det["hours"][chain] = [[r[0], round(r[idx], 4), r[1]] for r in hrs]
            mrows = sorted((r for r in rows if r["chain"] == chain),
                           key=lambda r: -(r["usd"] if chain == "codex" else r["credit"]))
            if mrows:
                det["models"][chain] = [[r["model"],
                                         round(r["usd"] if chain == "codex" else r["credit"], 4),
                                         r["req"]] for r in mrows]
        if det["hours"] or det["models"]:
            day_detail[ds] = det

    tot_cache = kpi["cache_tok"] or 0
    tot_in = kpi["in_tok"] or 0
    kpi["cache_rate"] = round(100.0 * tot_cache / (tot_cache + tot_in), 1) if (tot_cache + tot_in) else None
    kpi["max_dt"] = max_dt.strftime("%Y-%m-%d %H:%M") if max_dt else None
    kpi["range"] = f"{days[0]['day']} ~ {days[-1]['day']}" if days else ""
    kpi["gw_start"] = gw_start

    # 周环比: 近7天 vs 前7天 (以数据最后一天为锚, 口径与 summarize() 的 win() 一致)
    if days:
        last = datetime.date.fromisoformat(days[-1]["day"])

        def window_stats(offset_end, length=7):
            b = (last - datetime.timedelta(days=offset_end)).isoformat()
            a = (last - datetime.timedelta(days=offset_end + length - 1)).isoformat()
            seg = [x for x in days if a <= x["day"] <= b]
            ct = sum(tok[x["day"]]["cache_tok"] for x in seg if x["day"] in tok)
            it = sum(tok[x["day"]]["in_tok"] for x in seg if x["day"] in tok)
            cost = round(sum(x["cost"] for x in seg), 2)
            req = sum(x["req"] for x in seg)
            # credit 窗口若跨过网关接入日, 只累计接入后天数并按日均比较, 否则「未采集」被当成 0
            in_scope = [x for x in seg if not gw_start or x["day"] >= gw_start]
            credit = round(sum(x["credit"] for x in in_scope), 2)
            return {"cost": cost, "req": req,
                    "credit": credit, "credit_days": len(in_scope),
                    "credit_daily": round(credit / len(in_scope), 2) if in_scope else None,
                    "cache_rate": round(100.0 * ct / (ct + it), 1) if (ct + it) else None,
                    "cost_per_req": round(cost / req, 4) if req else None}
        kpi["wow"] = {"last7": window_stats(0), "prev7": window_stats(7)}
    tu = raw.get("token_usage")
    if isinstance(tu, dict):
        # 颜色由后端全量 rows + kpi.models 顺序唯一决定；只增补字段，不删 kpi/summary。
        tu = dict(tu)
        tu.update(token_usage.build_color_registry(tu.get("rows") or [], kpi.get("models")))
    return {"token_usage": tu, "kpi": kpi, "days": days, "hourly": hourly, "wh": wh,
            "day_detail": day_detail,
            "generated": datetime.datetime.now(BJ).strftime("%Y-%m-%d %H:%M")}


HTML = r"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WorkBuddy 用量看板</title>
<style>
  /* 主题变量由 Hermes ::preview 注入; fallback 用控制台深色主题, 内嵌用量页与独立打开观感一致 */
  :root { --c1:#4e79a7; --c2:#f28e2b; --c3:#59a14f; --c4:#b07aa1; --c5:#9c755f; }
  body { margin:0; color:var(--foreground, #e6edf3); background:#161b22; }
  .kpis { display:flex; gap:10px; flex-wrap:wrap; margin-bottom:14px; }
  .kpi { flex:1 1 120px; background:var(--card, #1c2330); border:1px solid var(--border, #30363d); border-radius:8px; padding:10px 14px; }
  .kpi .v { font-size:20px; font-weight:600; }
  .kpi .k { font-size:11px; color:var(--muted-foreground, #8b949e); margin-top:2px; }
  .kpi .d { font-size:10.5px; color:var(--muted-foreground, #8b949e); margin-top:3px; }
  .kpi .d b { color:var(--foreground, #e6edf3); }
  .card { background:var(--card, #1c2330); border:1px solid var(--border, #30363d); border-radius:8px; padding:12px 14px 8px; margin-bottom:14px; }
  .card h3 { margin:0 0 2px; font-size:14px; }
  .sub { font-size:11px; color:var(--muted-foreground, #8b949e); margin-bottom:6px; }
  svg { display:block; width:100%; }
  .legend { display:flex; gap:12px; flex-wrap:wrap; font-size:11px; color:var(--muted-foreground, #8b949e); margin:2px 0 4px; }
  .legend i { display:inline-block; width:10px; height:10px; border-radius:2px; margin-right:4px; vertical-align:-1px; }
  .pies { display:flex; gap:14px; flex-wrap:wrap; }
  .piebox { flex:1 1 300px; min-width:280px; }
  .piebox h4 { margin:0 0 4px; font-size:12px; font-weight:600; }
  #tip { position:fixed; display:none; z-index:9; pointer-events:none; background:var(--card, #1c2330);
         border:1px solid var(--border, #30363d); border-radius:6px; padding:6px 9px; font-size:12px;
         color:var(--foreground, #e6edf3); box-shadow:0 2px 10px rgba(0,0,0,.18); max-width:260px; }
  .meta { font-size:11px; color:var(--muted-foreground, #8b949e); padding:2px 2px 8px; line-height:1.6; }
  code { font-size:11px; }
</style>
</head>
<body>
<div class="card"><h3 id="hourTitle">每小时请求次数（按模型堆叠）</h3><div class="sub" id="hourSub">每根柱 = 1 小时的请求次数（两链合计），按模型堆叠上色；配色与 Token 面板共用（来源链, 模型）注册表 · 单击柱设置小时穿透，再次单击取消 · 已选小时整列高亮 · 由 Token 面板统一绘制，与本页 Token 图联动</div><div id="chHour"></div><div class="tk-hour-legend" id="hourLegend"></div></div>
<div class="card"><h3 id="hourGTitle">每小时已验证 Token（按模型堆叠）</h3><div class="sub" id="hourGSub">每根柱 = 1 小时的已验证 Token，按模型堆叠上色；未验证请求不补 0、不计入柱高 · 单击柱设置小时穿透，再次单击取消 · 与饼图、每日堆叠、热力图联动</div><div id="chHourG"></div><div class="tk-hour-legend" id="hourGLegend"></div></div>
<div class="card"><h3 id="heatTitle">星期 × 小时 日均 Token 热力图</h3><div class="sub" id="heatSub">每格 = 星期几 × 小时的日均已验证 Token（该星期合计 ÷ 统计期间该星期出现次数）· 颜色越深日均 Token 越多 · 右侧 = 该星期日均 Token · 悬停看总 Token / 日均 / 请求数 / top 模型 · 单击格设置小时穿透（选中小时列高亮、选中日所在行高亮）</div><div id="chHeat"></div></div>
<div class="card"><h3>旧口径缓存指标（仅供历史参考）</h3><div class="sub" id="cacheSub">旧版计算（输入是否已含缓存未归一化）, 两链合并 — 越高越省, 掉下去通常是长间隔后冷启动</div><div id="chCache"></div></div>
<div class="card"><h3>请求失败率(按天)</h3><div class="sub">HTTP 状态 ≥400 或带错误记录(含 incomplete) ÷ 当天请求数(两链合计) · 悬停看分链失败数</div><div id="chErr"></div></div>
<div class="card"><h3>平均响应延迟(按天)</h3><div class="sub">两链各自的平均响应秒数 · 悬停看平均首 token 时间(TTFT) · 仅统计有延迟记录的请求, 无数据日断线不按零值连接</div><div id="chLat"></div></div>
<div class="meta" id="meta"></div>
<div id="tip"></div>
<script>
const D = __DATA__;
let SEL = { day: null }; // 穿透选中日: null = 全程汇总; 点击任一日期柱后为该日 (时段分布/模型饼图跟随)
const NS = "http://www.w3.org/2000/svg";
const COLORS = ["var(--c1)","var(--c2)","var(--c3)","var(--c4)","var(--c5)",
  "#e69f00","#56b4e9","#009e73","#cc79a7","#f0e442"]; // 后 5 个为 Okabe-Ito 扩展色
// 单链模型总数可超调色板长度 (网关链 18 个): 前 10 个用固定色, 其余按模型序号走 47° 色环补足;
// 按序号而非出现位置取色, 保证同一模型在堆叠柱/饼图/图例三处颜色恒定且互不重复
const colorAt = i => i >= 0 && i < COLORS.length ? COLORS[i] : `hsl(${(i * 47 % 360 + 360) % 360} 62% 52%)`;
const MUTED = "var(--muted-foreground, #8b949e)", GRID = "var(--border, #30363d)", FG = "var(--foreground, #e6edf3)", ACC = "var(--accent, #4e79a7)";
const $ = s => document.querySelector(s);
const fmtMoney = v => v == null || !v ? "-" : "$" + (v >= 100 ? v.toFixed(0) : v.toFixed(2));
const fmtCredit = v => v == null || !v ? "-" : (v >= 1000 ? Math.round(v).toLocaleString("en-US") : v.toFixed(1)) + " 点";
const fmtPrice = v => v == null || !v ? "-" : "$" + (v >= 1 ? v.toFixed(2) : v.toFixed(4)); // 均价<1$ 需4位小数, 与周环比口径一致
const fmtInt = v => (v == null ? "-" : v.toLocaleString("en-US"));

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
// tooltip
const tip = $("#tip");
function showTip(html, ev) { tip.innerHTML = html; tip.style.display = "block"; moveTip(ev); }
function escapeHtml(value) {
  const node = document.createElement("span");
  node.textContent = String(value ?? "");
  return node.innerHTML;
}
function moveTip(ev) {
  const pad = 12, r = tip.getBoundingClientRect();
  let x = ev.clientX + pad, y = ev.clientY + pad;
  if (x + r.width > innerWidth - 8) x = ev.clientX - r.width - pad;
  if (y + r.height > innerHeight - 8) y = ev.clientY - r.height - pad;
  tip.style.left = x + "px"; tip.style.top = y + "px";
}
function hideTip() { tip.style.display = "none"; }
function bindTip(e, html) {
  e.addEventListener("mousemove", ev => showTip(html, ev));
  e.addEventListener("mouseleave", hideTip);
}

// 通用坐标架: 返回 {svg, w, h, ml, mr, mt, mb, pw, ph}
function frame(sel, h, mr) {
  const box = $(sel); box.innerHTML = "";
  const w = Math.max(box.clientWidth, 320);
  const svg = el("svg", { viewBox: `0 0 ${w} ${h}`, height: h }, box);
  const ml = 44, mt = 10, mb = 22;
  return { svg, w, h, ml, mr: mr || 10, mt, mb, pw: w - ml - (mr || 10), ph: h - mt - mb };
}
function yGrid(fr, y, vals, fmt, ml, pw) {
  vals.forEach(v => {
    const yy = y(v);
    el("line", { x1: ml, x2: ml + pw, y1: yy, y2: yy, stroke: GRID, "stroke-width": 1 }, fr.owner);
    el("text", { x: ml - 6, y: yy + 4, "text-anchor": "end", "font-size": 10.5, fill: MUTED }, fr.owner).textContent = fmt(v);
  });
}
// 柱带通用画法: 每天一根柱 + 可选均线/请求线, x 轴为 D.days
// opts.startDay: 该日之前为「未接入」(虚竖线分隔, 悬停注明, 不按零值解读)
// opts.markTop: 白框描边全程最高 N 天, 悬停标注名次
function drawDailyBand(sel, valKey, fmt, barColor, opts) {
  const days = D.days, H = 200;
  const f = frame(sel, H, opts.reqLine ? 44 : 10), { svg, ml, mr, mt, pw, ph } = f;
  const vals = days.map(d => d[valKey]);
  const maxV = niceMax(Math.max(...vals, 0.1));
  const yV = v => mt + ph - (v / maxV) * ph;
  f.owner = svg;
  yGrid(f, yV, Array.from({length: 5}, (_, i) => maxV * i / 4), fmt, ml, pw);
  if (opts.reqLine) {
    const maxR = niceMax(Math.max(...days.map(d => d.req), 1));
    const yR = v => mt + ph - (v / maxR) * ph;
    Array.from({length: 5}, (_, i) => maxR * i / 4).forEach(v =>
      el("text", { x: ml + pw + 6, y: yR(v) + 4, "font-size": 10.5, fill: MUTED }, svg).textContent = Math.round(v));
    el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
    el("path", { d: days.map((d, i) => `${i ? "L" : "M"}${ml + pw / days.length * i + pw / days.length / 2},${yR(d.req)}`).join(""),
      fill: "none", stroke: "var(--c2)", "stroke-width": 1.6 }, svg);
  } else {
    el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
  }
  const n = days.length, band = pw / n, bw = Math.max(band * 0.72, 1.5);
  const step = Math.max(1, Math.ceil(n / 10));
  // 接入日虚竖线 + 标注
  if (opts.startDay) {
    const si = days.findIndex(d => d.day >= opts.startDay);
    if (si > 0) {
      const sx = ml + band * si;
      el("line", { x1: sx, x2: sx, y1: mt, y2: mt + ph, stroke: MUTED, "stroke-width": 1, "stroke-dasharray": "3 3" }, svg);
      el("text", { x: sx + 4, y: mt + 10, "font-size": 10, fill: MUTED }, svg)
        .textContent = `${opts.startDay.slice(5)} 起接入`;
    }
  }
  // 全程最高 N 天白框
  if (opts.markTop)
    days.map((d, i) => ({ v: d[valKey] || 0, i })).filter(o => o.v > 0)
      .sort((a, b) => b.v - a.v).slice(0, opts.markTop)
      .forEach((o, rank) => {
        days[o.i]._top = rank + 1;
        el("rect", { x: ml + band * o.i + (band - bw) / 2 - 1.5, y: yV(o.v) - 1.5, width: bw + 3,
                     height: Math.max(mt + ph - yV(o.v), 0.5) + 3,
                     fill: "none", stroke: FG, "stroke-width": 1.2, rx: 2.5 }, svg);
      });
  // 穿透选中日: 半透明背景列 (画在柱后方, 不遮挡数据)
  if (SEL.day) {
    const si = days.findIndex(d => d.day === SEL.day);
    if (si >= 0)
      el("rect", { x: ml + band * si, y: mt, width: band, height: ph, fill: ACC, "fill-opacity": 0.12, rx: 2 }, svg);
  }
  const topNote = d => d._top ? `全程第${d._top}高 · ` : "";
  const gwNote = d => opts.startDay && d.day < opts.startDay ? "未接入" : `<b>${fmtCredit(d.credit)}</b>`;
  days.forEach((d, i) => {
    const x = ml + band * i + (band - bw) / 2, y0 = mt + ph, v = d[valKey];
    if (v > 0) {
      const bar = el("rect", { x, y: yV(v), width: bw, height: Math.max(y0 - yV(v), 0.5),
        fill: barColor, rx: 1.5, "fill-opacity": d.partial ? 0.4 : 0.85 }, svg);
      bindTip(bar, `<b>${d.day}</b>${d.partial ? " · 数据不完整" : ""}<br>${topNote(d)}${opts.name} <b>${fmt(v)}</b>`);
    }
    if (i % step === 0 || i === n - 1)
      el("text", { x: x + bw / 2, y: mt + ph + 14, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg).textContent = d.label;
  });
  if (opts.maKey) {
    // 均线跳过 null (网关接入前) 与接入日前, 只连接有效段
    const pts = days.map((d, i) => ({ v: d[opts.maKey], i }))
      .filter(p => p.v != null && (!opts.startDay || days[p.i].day >= opts.startDay));
    if (pts.length)
      el("path", { d: pts.map((p, j) => `${j ? "L" : "M"}${ml + band * p.i + band / 2},${yV(p.v)}`).join(""),
        fill: "none", stroke: MUTED, "stroke-width": 1.5, "stroke-dasharray": "4 3" }, svg);
  }
  // 悬停列: 两链合计一并列出
  days.forEach((d, i) => {
    const hit = el("rect", { x: ml + band * i, y: mt, width: band, height: ph, fill: "transparent" }, svg);
    bindTip(hit, `<b>${d.day}</b>${d.partial ? " · 数据不完整" : ""}<br>${topNote(d)}WorkBuddy <b>${fmtMoney(d.cost)}</b> · 网关 ${gwNote(d)}<br>${fmtInt(d.req)} 次<br>点击穿透该日`);
    hit.style.cursor = "pointer";
    hit.addEventListener("click", () => toggleDay(d.day));
  });
}
// 堆叠柱带: 按 key 取每段的值
function drawStackBand(sel, partsKey, valKey, fmt, legendBox, chainName) {
  const days = D.days, H = 200;
  const names = D.kpi.models.filter(m => m.chain === chainName).map(m => m.model);
  const f = frame(sel, H), { svg, ml, mt, pw, ph } = f;
  const maxV = niceMax(Math.max(...days.map(d => d[valKey]), 0.1));
  const yV = v => mt + ph - (v / maxV) * ph;
  f.owner = svg;
  yGrid(f, yV, Array.from({length: 5}, (_, i) => maxV * i / 4), fmt, ml, pw);
  el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
  const n = days.length, band = pw / n, bw = Math.max(band * 0.72, 1.5);
  const step = Math.max(1, Math.ceil(n / 10));
  // 网关链: 接入日虚竖线 (之前为未采集, 堆叠区留空)
  const startDay = chainName === "gateway" ? D.kpi.gw_start : null;
  if (startDay) {
    const si = days.findIndex(d => d.day >= startDay);
    if (si > 0) {
      const sx = ml + band * si;
      el("line", { x1: sx, x2: sx, y1: mt, y2: mt + ph, stroke: MUTED, "stroke-width": 1, "stroke-dasharray": "3 3" }, svg);
      el("text", { x: sx + 4, y: mt + 10, "font-size": 10, fill: MUTED }, svg)
        .textContent = `${startDay.slice(5)} 起接入`;
    }
  }
  // 穿透选中日: 半透明背景列 (画在分段柱后方)
  if (SEL.day) {
    const si = days.findIndex(d => d.day === SEL.day);
    if (si >= 0)
      el("rect", { x: ml + band * si, y: mt, width: band, height: ph, fill: ACC, "fill-opacity": 0.12, rx: 2 }, svg);
  }
  days.forEach((d, i) => {
    const x = ml + band * i + (band - bw) / 2;
    let acc = 0;
    const segs = (d[partsKey] || []).map((p, j) => ({ ...p, j })).filter(p => p[valKey] > 0);
    segs.forEach(p => {
      const y1 = yV(acc), y2 = yV(acc + p[valKey]);
      const r = el("rect", { x, y: y2, width: bw, height: Math.max(y1 - y2, 0.4),
        fill: colorAt(names.indexOf(p.model)),
        rx: 0, "fill-opacity": d.partial ? 0.45 : 0.9 }, svg);
      bindTip(r, `<b>${d.day}</b><br>${escapeHtml(p.model)}: ${fmt(p[valKey])}`);
      acc += p[valKey];
    });
    if (acc > 0) {
      const hit = el("rect", { x: ml + band * i, y: mt, width: band, height: ph, fill: "transparent" }, svg);
      bindTip(hit, `<b>${d.day}</b>${d.partial ? " · 数据不完整" : ""}<br>合计 <b>${fmt(acc)}</b><br>` +
        segs.map(p => `${escapeHtml(p.model)} ${fmt(p[valKey])}`).join("<br>") + "<br>点击穿透该日");
      hit.style.cursor = "pointer";
      hit.addEventListener("click", () => toggleDay(d.day));
    }
    if (i % step === 0 || i === n - 1)
      el("text", { x: x + bw / 2, y: mt + ph + 14, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg).textContent = d.label;
  });
  if (legendBox) {
    const box = $(legendBox);
    if (box.dataset[chainName] !== "1") {
      box.insertAdjacentHTML("beforeend", names.map((m, i) =>
        `<span><i style="background:${colorAt(i)}"></i>${escapeHtml(m)}</span>`).join(""));
      box.dataset[chainName] = "1";
    }
  }
}

// 元信息与审计脚注: C3/C4 删除头部卡片后, #meta 成为唯一写入目标
function renderMeta() {
  const k = D.kpi;
  const scope = k.requests
    ? `数据范围 ${k.range} (UTC+8) · 截至 ${k.max_dt} · 生成于 ${D.generated} · 浅色日期的数据可能不完整`
    : "尚无用量记录。";
  // 审计脚注 (03 文档 §5(C)): 被删 KPI 的口径说明保留在说明区, 不做头部卡
  const audit = " · 口径说明：成本与用量均为投入侧指标，不代表产出或价值；WorkBuddy 链 $ 为来源日志记录的估算成本，网关链为点数（credits），两者单位不同，不可相加或换算；请求次数为两链合并、未去重的活动量计数，含失败请求与自动化任务流量，不可当作人工使用量；旧口径缓存指标不可与 Token 面板缓存占比直接比较。";
  $("#meta").textContent = scope + audit;
}
// 文本超出 viewBox 宽度时整体压缩 (长模型名标签), 避免被 SVG 裁剪
function fitText(t, vbW) {
  try {
    const maxW = vbW - +t.getAttribute("x") - 3;
    if (t.getComputedTextLength() > maxW) {
      t.setAttribute("textLength", maxW);
      t.setAttribute("lengthAdjust", "spacingAndGlyphs");
    }
  } catch (e) { /* 元素未渲染时量宽失败则跳过 */ }
}
// 穿透交互: 已删除按模型构成卡后无日期柱入口; 保留仅供历史调用, 不再触碰已删节点
function toggleDay(ds) {
  SEL.day = SEL.day === ds ? null : ds;
  renderLegacyToken();
}
// 图5: 旧口径缓存指标 (两链合并)
function renderCache() {
  const days = D.days.filter(d => d.cache_rate != null), H = 200;
  const cc = D.kpi.chain_cache || {};
  const sub = $("#cacheSub");
  if (sub) // 分链披露: 两链提示词结构不同, 合并值掩盖差异
    sub.textContent = `旧版计算（输入是否已含缓存未归一化） — 全程: 两链合并 ${D.kpi.cache_rate ?? "-"}% · WorkBuddy ${cc.codex ?? "-"}% · 网关 ${cc.gateway ?? "-"}% — 越高越省, 掉下去通常是长间隔后冷启动`;
  const f = frame("#chCache", H), { svg, ml, mt, pw, ph } = f;
  const y = v => mt + ph - (v / 100) * ph;
  f.owner = svg;
  yGrid(f, y, [0, 25, 50, 75, 100], v => v + "%", ml, pw);
  el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
  const avg = D.kpi.cache_rate ?? 0;
  el("line", { x1: ml, x2: ml + pw, y1: y(avg), y2: y(avg), stroke: ACC, "stroke-width": 1, "stroke-dasharray": "5 3" }, svg);
  el("text", { x: ml + pw - 4, y: y(avg) - 4, "text-anchor": "end", "font-size": 10.5, fill: ACC }, svg).textContent = "全程 " + avg + "%";
  const n = days.length, band = pw / Math.max(n, 1);
  const step = Math.max(1, Math.ceil(n / 10));
  const path = days.map((d, i) => `${i ? "L" : "M"}${ml + band * i + band / 2},${y(d.cache_rate)}`).join("");
  el("path", { d: path, fill: "none", stroke: "var(--c3)", "stroke-width": 1.8 }, svg);
  days.forEach((d, i) => {
    const cx = ml + band * i + band / 2, cy = y(d.cache_rate);
    const dot = el("circle", { cx, cy, r: 3, fill: "var(--c3)", "fill-opacity": 0 }, svg);
    const hit = el("rect", { x: ml + band * i, y: mt, width: band, height: ph, fill: "transparent" }, svg);
    bindTip(hit, `<b>${d.day}</b><br>旧口径缓存指标 <b>${d.cache_rate}%</b>`);
    dot.addEventListener("mouseenter", () => dot.setAttribute("fill-opacity", 1));
    dot.addEventListener("mouseleave", () => dot.setAttribute("fill-opacity", 0));
    if (i % step === 0 || i === n - 1)
      el("text", { x: cx, y: mt + ph + 14, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg).textContent = d.label;
  });
}

// 图6: 请求失败率(按天) — 失败 = HTTP≥400 或带错误记录(含 incomplete), 两链合并
function renderErr() {
  const days = D.days, H = 160;
  const f = frame("#chErr", H), { svg, ml, mt, pw, ph } = f;
  f.owner = svg;
  const rates = days.map(d => d.req ? 100 * (d.err || 0) / d.req : 0);
  const maxV = niceMax(Math.max(...rates, 1));
  const yV = v => mt + ph - (v / maxV) * ph;
  yGrid(f, yV, Array.from({length: 5}, (_, i) => maxV * i / 4), v => (Math.round(v * 10) / 10) + "%", ml, pw);
  el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
  const n = days.length, band = pw / n, bw = Math.max(band * 0.72, 1.5);
  const step = Math.max(1, Math.ceil(n / 10));
  days.forEach((d, i) => {
    const x = ml + band * i + (band - bw) / 2, v = rates[i];
    if (v > 0)
      el("rect", { x, y: yV(v), width: bw, height: Math.max(mt + ph - yV(v), 0.5),
                   fill: "var(--c2)", rx: 1.5, "fill-opacity": 0.85 }, svg);
    if (i % step === 0 || i === n - 1)
      el("text", { x: x + bw / 2, y: mt + ph + 14, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg).textContent = d.label;
  });
  days.forEach((d, i) => {
    const hit = el("rect", { x: ml + band * i, y: mt, width: band, height: ph, fill: "transparent" }, svg);
    bindTip(hit, `<b>${d.day}</b><br>失败 <b>${d.err || 0}</b> / ${fmtInt(d.req)} 次 (${rates[i].toFixed(1)}%)<br>WorkBuddy ${d.err_codex || 0} · 网关 ${d.err_gw || 0}`);
  });
}
// 图7: 平均响应延迟(按天, 秒) — 两链各一条线, 无数据日断线不按零值连接
function renderLat() {
  const days = D.days, H = 200;
  const f = frame("#chLat", H), { svg, ml, mt, pw, ph } = f;
  f.owner = svg;
  const series = [["lat_codex", ACC], ["lat_gw", "var(--c4)"]];
  const maxV = niceMax(Math.max(...days.flatMap(d => series.map(([k]) => (d[k] || 0) / 1000)), 0.1));
  const yV = v => mt + ph - (v / maxV) * ph;
  yGrid(f, yV, Array.from({length: 5}, (_, i) => maxV * i / 4), v => (Math.round(v * 10) / 10) + "s", ml, pw);
  el("line", { x1: ml, x2: ml + pw, y1: mt + ph, y2: mt + ph, stroke: FG, "stroke-width": 1 }, svg);
  const n = days.length, band = pw / Math.max(n, 1);
  const step = Math.max(1, Math.ceil(n / 10));
  series.forEach(([key, color]) => {
    let seg = [];
    const flush = () => {
      if (seg.length > 1)
        el("path", { d: seg.map((p, j) => `${j ? "L" : "M"}${p[0]},${p[1]}`).join(""),
                     fill: "none", stroke: color, "stroke-width": 1.8 }, svg);
      seg = [];
    };
    days.forEach((d, i) => {
      if (d[key] == null) { flush(); return; }
      seg.push([ml + band * i + band / 2, yV(d[key] / 1000)]);
    });
    flush();
  });
  // 线色图例
  el("text", { x: ml + pw, y: mt + 4, "text-anchor": "end", "font-size": 10, fill: ACC }, svg).textContent = "— WorkBuddy 链";
  el("text", { x: ml + pw, y: mt + 16, "text-anchor": "end", "font-size": 10, fill: "var(--c4)" }, svg).textContent = "— 网关链";
  const fmtMs = v => v == null ? "-" : (v / 1000).toFixed(2) + "s";
  days.forEach((d, i) => {
    const hit = el("rect", { x: ml + band * i, y: mt, width: band, height: ph, fill: "transparent" }, svg);
    bindTip(hit, `<b>${d.day}</b><br>WorkBuddy 平均 ${fmtMs(d.lat_codex)} · TTFT ${fmtMs(d.ttft_codex)}<br>网关 平均 ${fmtMs(d.lat_gw)} · TTFT ${fmtMs(d.ttft_gw)}`);
    if (i % step === 0 || i === n - 1)
      el("text", { x: ml + band * i + band / 2, y: mt + ph + 14, "text-anchor": "middle", "font-size": 10, fill: MUTED }, svg).textContent = d.label;
  });
}

// Token 图（#chHour/#chHourG/#chHeat）由 token_usage.py 的 window.TK.renderLegacy() 统一绘制，
// 本模板不再保留旧 renderHour/renderHeat，避免两套数据源。
function renderLegacyToken() { if (window.TK && typeof window.TK.renderLegacy === "function") window.TK.renderLegacy(); }
function renderAll() { renderLegacyToken(); renderCache(); renderErr(); renderLat(); renderMeta(); }
let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(renderAll, 150); });
renderAll();
</script>
</body>
</html>
"""


def write_json(path, payload):
    """原子写快照 JSON (控制台容器直接读该文件, 不能让它读到半截数据)。"""
    doc = dict(payload, summary=summarize(payload))
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".usage-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, allow_nan=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return path


def summarize(p):
    """给 stdout 的复盘摘要, 供周报/会话引用。

    成本双单位: *_cost_usd / peak_hour_by_cost / top_cost_days / model_avg_cost_per_req
    只统计 WorkBuddy 链 (美元); 网关链用对应的 *_credit / *_by_credit 字段。
    """
    days = p["days"]
    k = p["kpi"]

    def win(a, b, key="cost"):
        seg = [d for d in days if a <= d["day"] <= b]
        return (round(sum(d[key] for d in seg), 2), sum(d["req"] for d in seg))

    last7 = prev7 = last7c = (0, 0)
    if days:
        last = datetime.date.fromisoformat(days[-1]["day"])
        prev_end = (last - datetime.timedelta(days=7)).isoformat()
        prev_start = (last - datetime.timedelta(days=13)).isoformat()
        last7 = win((last - datetime.timedelta(days=6)).isoformat(), days[-1]["day"])
        prev7 = win(prev_start, prev_end)
        last7c = win((last - datetime.timedelta(days=6)).isoformat(), days[-1]["day"], "credit")
    top_days = sorted(days, key=lambda d: -d["cost"])[:3]
    top_credit_days = sorted(days, key=lambda d: -d["credit"])[:3]
    peak_hour = max(p["hourly"], key=lambda h: h["cost"])
    peak_credit_hour = max(p["hourly"], key=lambda h: h["credit"])
    peak_req_hour = max(p["hourly"], key=lambda h: h["req"])
    cells = [(r["wd"], hi, r["rows"][0][hi], r["rows"][1][hi]) for r in p["wh"] for hi in range(24)]
    peak_cell = max(cells, key=lambda c: c[2])
    mreq = [{"model": m["model"], "avg_usd": round(m["cost"] / m["req"], 4) if m["req"] else None,
             "req": m["req"], "cost": m["cost"]}
            for m in k["models"] if m["chain"] == "codex"]
    mgw = [{"model": m["model"], "avg_credit": round(m["cost"] / m["req"], 4) if m["req"] else None,
            "req": m["req"], "credit": m["cost"]}
           for m in k["models"] if m["chain"] == "gateway"]
    return {
        "range": k["range"], "as_of": k["max_dt"],
        "total_cost_usd": k["cost"], "requests": k["requests"],
        "codex_requests": k["codex_requests"], "gateway_requests": k["gateway_requests"],
        "total_cost_credit": k["credit"],
        "cache_rate_pct": k["cache_rate"],
        "last7_cost_req": last7, "prev7_cost_req": prev7, "last7_credit_req": last7c,
        "top_cost_days": [{"day": d["day"], "cost": d["cost"], "req": d["req"]} for d in top_days],
        "top_credit_days": [{"day": d["day"], "credit": d["credit"], "req": d["req"]} for d in top_credit_days],
        "peak_hour_by_cost": {"hour": peak_hour["hour"], "cost": peak_hour["cost"]},
        "peak_hour_by_credit": {"hour": peak_credit_hour["hour"], "credit": peak_credit_hour["credit"]},
        "peak_hour_by_req": {"hour": peak_req_hour["hour"], "req": peak_req_hour["req"]},
        "peak_weekday_hour": {"when": f"{peak_cell[0]} {peak_cell[1]:02d}时", "req": peak_cell[2], "cost_usd": peak_cell[3]},
        "model_avg_cost_per_req": mreq, "model_avg_credit_per_req": mgw,
    }


def render_html(payload):
    """把快照渲染成自包含看板 HTML（宿主报表与控制台 /usage/dashboard 共用同一模板）。"""
    import token_usage
    legacy = HTML.replace("__DATA__", json.dumps(payload, ensure_ascii=False).replace("</", "<\\/"))
    return legacy.replace("<body>", "<body>" + token_usage.render_panel(payload.get("token_usage")) + "<h2>运行诊断</h2>", 1)


def write_text(path, text):
    """原子写文本文件（看板 HTML），与 write_json 相同的临时文件 + os.replace 模式。"""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".usage-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DB)
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--json", dest="json_out", default=None,
                    help="额外输出图表数据 JSON 快照 (供控制台 /api/usage 读取)")
    a = ap.parse_args()
    with closing(sqlite3.connect(Path(a.db).resolve().as_uri() + "?mode=ro", uri=True)) as db, db:
        db.execute("BEGIN")
        payload = build_payload(load(db))
    html = render_html(payload)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as fh:
        fh.write(html)
    result = {"out": a.out, "summary": summarize(payload)}
    if a.json_out:
        result["json"] = write_json(a.json_out, payload)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
