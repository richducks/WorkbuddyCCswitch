"""Source-verified token accounting; never infer tokens from credits.
Gateway input includes cache reads. CC Switch schema v13 records input semantics.
Chains are separated because cross-source request identity has not been established.
"""
from pathlib import Path
from contextlib import closing
import sqlite3,json
from collections import defaultdict

# Keep in sync with usage_charts.py JS COLORS: 5 CSS vars + 5 Okabe-Ito colors.
PALETTE=["var(--c1)","var(--c2)","var(--c3)","var(--c4)","var(--c5)","#e69f00","#56b4e9","#009e73","#cc79a7","#f0e442"]

def colorAt(index):
    return PALETTE[index] if 0 <= index < len(PALETTE) else f"hsl({index * 47 % 360} 62% 52%)"

def build_color_registry(rows, kpi_models=None):
    # Color identity is (chain, model); model_kind only changes labels/borders.
    chains=("gateway","codex")
    preferred={c:[] for c in chains}
    if kpi_models:
        if isinstance(kpi_models,dict):
            items=[]
            for chain,models in kpi_models.items():
                for m in models:
                    items.append({"chain":chain,"model":m.get("model") if isinstance(m,dict) else m})
        else:
            items=kpi_models
        for item in items:
            if isinstance(item,dict):chain,model=item.get("chain"),item.get("model")
            elif isinstance(item,(tuple,list)) and len(item)>=2:chain,model=item[0],item[1]
            else:continue
            if chain in preferred and isinstance(model,str) and model and model not in preferred[chain]:
                preferred[chain].append(model)
    seen={c:set(preferred[c]) for c in chains}
    row_models={c:set() for c in chains}
    for row in rows or []:
        chain,model=row.get("chain"),row.get("model")
        if chain in row_models and isinstance(model,str) and model:row_models[chain].add(model)
    ordered=[]
    for chain in chains:
        for model in preferred[chain]:ordered.append((chain,model))
        # Sort row-only models so the registry is independent of row order/filtering.
        for model in sorted(row_models[chain]-seen[chain]):ordered.append((chain,model))
    registry=[{"chain":c,"model":m,"color":colorAt(i),"index":i} for i,(c,m) in enumerate(ordered)]
    return {"color_registry":registry,"color_palette":list(PALETTE)}

def integer(v):
    return v if type(v) is int and v >= 0 else None

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS token_observations (
        request_id TEXT NOT NULL, created_ts INTEGER NOT NULL, chain TEXT NOT NULL,
        input_total INTEGER, output INTEGER, cache_read INTEGER, cache_write INTEGER,
        total INTEGER, quality TEXT NOT NULL,
        PRIMARY KEY(request_id,created_ts,chain))""")

def gateway_observation(reqid,ts,row):
    i,o,c,t=[integer(row.get(k)) for k in ("inputTokens","outputTokens","cachedTokens","totalTokens")]
    valid=i is not None and o is not None and (t is None or t==i+o)
    if c is not None and i is not None and c>i:valid=False
    if not valid:return (reqid,ts,"gateway",None,None,None,None,None,"missing_or_conflict")
    return (reqid,ts,"gateway",i,o,c,None,i+o,"reported_fields")

def codex_observations(source):
    if not source:return []
    with closing(sqlite3.connect(Path(source).resolve().as_uri()+"?mode=ro",uri=True)) as db:
        cols={r[1] for r in db.execute("pragma table_info(proxy_request_logs)")}
        if not {"input_token_semantics","cache_creation_tokens"}.issubset(cols):
            return []  # legacy source has no explicit semantics
        rows=[]
        for rid,ts,i,o,c,w,sem in db.execute("""SELECT request_id,created_at,input_tokens,output_tokens,
            cache_read_tokens,cache_creation_tokens,input_token_semantics FROM proxy_request_logs"""):
            i,o,c,w=map(integer,(i,o,c,w))
            valid=i is not None and o is not None and c is not None and w is not None and sem in (1,2)
            if sem==1 and valid and c+w>i:valid=False
            # Schema v13: 1 total-inclusive; 2 fresh input; 0 legacy ambiguity.
            # All-zero historical CC Switch rows lack proof of actual usage.
            if valid and i==o==c==w==0:valid=False
            if not valid:rows.append((rid,ts,"codex",None,None,None,None,None,"missing_or_legacy_semantics"));continue
            prompt=i if sem==1 else i+c+w
            rows.append((rid,ts,"codex",prompt,o,c,w,prompt+o,"schema_v13"))
        return rows

def save(db,rows):
    init(db)
    # Only attach to an actual existing request from the same source. A source can
    # rotate; absent rows stay unverified; do not delete older verified observations.
    db.executemany("""INSERT INTO token_observations
        SELECT ?,?,?,?,?,?,?,?,? WHERE EXISTS(
          SELECT 1 FROM requests WHERE request_id=? AND created_ts=? AND chain=?)
        ON CONFLICT(request_id,created_ts,chain) DO UPDATE SET
        input_total=excluded.input_total, output=excluded.output, cache_read=excluded.cache_read,
        cache_write=excluded.cache_write,total=excluded.total,quality=excluded.quality
        WHERE token_observations.total IS NULL OR excluded.total IS NOT NULL""",
        ((*r,*r[:3]) for r in rows))

def external_rows(db, cutoff_day=None):
    """external_token_usage（Hermes ChatGPT/Codex 直连）→ token_usage 行结构。

    只保留严格晚于 CC Switch codex 最大日期的行；表缺失或为空时返回 []。
    外部分摊行的 Token 直接来自服务端 usage 表，故 verified = requests。
    账本里存的是源库原始 input_tokens；本函数把它归一到全表口径
    “输入含缓存”（input = input + cache_read + cache_write），使
    total = input + output 与网关/CC Switch 行一致。
    """
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_token_usage'").fetchone():
        return []
    if cutoff_day is None:
        row = db.execute("SELECT MAX(date(created_ts,'unixepoch','+8 hours')) FROM requests WHERE chain='codex'").fetchone()
        cutoff_day = row[0] if row else None
    rows = []
    for day, hour, chain, model, requests, inp, out, cache_read, cache_write, total in db.execute(
            """SELECT day, hour, chain, model, requests, input, output, cache_read,
                      cache_write, total FROM external_token_usage ORDER BY day, hour, chain, model"""):
        if not day or (cutoff_day and day <= cutoff_day):
            continue  # 与 CC Switch 同日期重叠时以 CC Switch 为准，不重复计量
        requests = int(requests or 0)
        if inp is None:
            prompt = None  # 未验证行不补 0
        else:
            cache_read = cache_read or 0
            cache_write = cache_write or 0
            prompt = inp + cache_read + cache_write
            out = out or 0
            total = total if total is not None else prompt + out
        rows.append({"day": day, "hour": int(hour), "chain": chain, "model": model,
                     "model_kind": "source_model", "requests": requests, "verified": requests,
                     "input": prompt, "output": out, "cache_read": cache_read,
                     "cache_write": cache_write, "total": total,
                     "cache_read_known": requests, "cache_write_known": requests})
    return rows


def load(db):
    exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='token_observations'").fetchone()
    join=("LEFT JOIN token_observations t ON t.request_id=r.request_id AND t.created_ts=r.created_ts AND t.chain=r.chain" if exists else
          "LEFT JOIN (SELECT NULL AS request_id,NULL AS created_ts,NULL AS chain,NULL AS input_total,NULL AS output,NULL AS cache_read,NULL AS cache_write,NULL AS total) t ON 0")
    result=[]
    for row in db.execute(f"""SELECT date(r.created_ts,'unixepoch','+8 hours'),
          CAST(strftime('%H',r.created_ts,'unixepoch','+8 hours') AS INTEGER),
          r.chain,
          COALESCE(NULLIF(r.resolved_model,''),NULLIF(r.model,''),'unknown'),
          CASE WHEN r.chain='gateway' AND (r.resolved_model IS NULL OR trim(r.resolved_model)='') THEN 'requested'
               WHEN r.chain='gateway' THEN 'resolved' ELSE 'source_model' END,
          COUNT(*),COUNT(t.total),SUM(t.input_total),SUM(t.output),SUM(t.cache_read),SUM(t.cache_write),SUM(t.total),
          COUNT(t.cache_read),COUNT(t.cache_write)
        FROM requests r {join}
        GROUP BY 1,2,3,4,5 ORDER BY 1,2,3,4,5"""):
        result.append(dict(zip(("day","hour","chain","model","model_kind","requests","verified","input","output","cache_read","cache_write","total","cache_read_known","cache_write_known"),row)))
    # 外部来源与 requests 合流：同一行结构、同一 hour 字段；旧字段全部保留。
    result.extend(external_rows(db))
    result.sort(key=lambda r: (r["day"] or "", r["hour"] if r["hour"] is not None else 0,
                               r["chain"] or "", r["model"] or "", r["model_kind"] or ""))
    data={"schema":1,"timezone":"Asia/Shanghai","rows":result,
          "policy":"来源分开；输入含缓存；总Token=归一化输入+输出；未验证不是零；网关实际模型缺失时标记请求模型"}
    # 网关接入日：与 usage_charts.build_payload 的 gw_start 同口径——
    # 取所有 chain=gateway 行（含 total=null 的未验证行）的最早日期。
    gw_days=[r["day"] for r in result if r["chain"]=="gateway" and r["day"]]
    data["gw_start"]=min(gw_days) if gw_days else None
    data.update(build_color_registry(result))
    return data

def summarize(data):
    groups={}
    for r in data["rows"]:
        g=groups.setdefault(r["chain"],{"requests":0,"verified":0,"input":None,"output":None,"cache_read":None,"cache_write":None,"total":None})
        for k in ("requests","verified"):g[k]+=r[k]
        for k in ("input","output","cache_read","cache_write","total"):
            if r[k] is not None:g[k]=(g[k] or 0)+r[k]
    return groups

def render_panel(data):
    # Dynamic data is JSON, escaped before insertion. Tooltip/labels use escapeHtml or textContent.
    data=data or {"rows":[]}
    payload=json.dumps(data,ensure_ascii=False).replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
    return """<section id="token-panel" class="card"><h2 style="margin:0 0 8px">Token 用量分析</h2>
    <p class="sub">按实际来源统计；两条链可能重复记录同一请求，因此不相加。输入已含缓存，不重复加到总量。缺失或旧口径记为未验证。穿透路径：总览 → 饼图点颜色选模型 → 每日 Token 柱状图跟着只显示该模型 → 时段柱/热力图选小时；再次点击同一项取消，点饼图中心返回总览。</p>
    <style>#token-panel .tk-filters{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}#token-panel select,#token-panel input,#token-panel button{background:#1c2330;color:#e6edf3;border:1px solid #465369;padding:8px;border-radius:6px;font:inherit}#token-panel .tk-scroll{overflow:auto}#token-panel table{width:100%;border-collapse:collapse;font-size:13px}#token-panel th,#token-panel td{padding:9px;text-align:right;border-bottom:1px solid #30363d;white-space:nowrap}#token-panel th:first-child,#token-panel td:first-child{text-align:left}#token-panel .tk-bar{display:inline-block;background:#59a14f;height:8px;border-radius:2px;vertical-align:middle;margin:0 7px;min-width:1px}#token-panel small{display:block;color:#9ba9bb}#token-panel .tk-pie-wrap{display:flex;gap:18px;align-items:flex-start;flex-wrap:wrap}#token-panel .tk-pie-chart{flex:0 0 260px;max-width:100%;text-align:center}#token-panel #tk-pie-svg{width:100%;height:auto;max-width:260px;min-width:220px}#token-panel .tk-center-label{fill:var(--muted-foreground,#9ba9bb);font-size:10px}#token-panel .tk-center-value{fill:var(--foreground,#e6edf3);font-size:16px;font-weight:600}#token-panel .tk-center-hint{fill:var(--muted-foreground,#9ba9bb);font-size:9px}#token-panel .tk-empty{min-height:18px;color:var(--muted-foreground,#9ba9bb);font-size:12px;margin:2px 0 0}#token-panel .tk-pie-side{flex:1 1 260px;min-width:220px}#token-panel .tk-legend{list-style:none;margin:0;padding:0;max-height:260px;overflow:auto;display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:6px 12px}#token-panel .tk-legend-item{display:flex;gap:8px;align-items:flex-start;font-size:12px;line-height:1.35;cursor:pointer;border-radius:4px;padding:2px 4px;margin:0}#token-panel .tk-legend-item:hover{background:#ffffff10}#token-panel .tk-legend-item.selected{outline:2px solid var(--accent,#4e79a7);background:#4e79a726}#token-panel .tk-swatch{flex:0 0 12px;width:12px;height:12px;border-radius:3px;margin-top:2px;border:1px solid var(--border,#465369)}#token-panel .tk-legend-item.requested .tk-swatch{border:2px dashed var(--foreground,#e6edf3);border-radius:0}#token-panel .tk-legend-name{font-weight:600;overflow-wrap:anywhere}#token-panel .tk-legend-item.selected .tk-legend-name{text-decoration:underline}#token-panel .tk-legend-note{grid-column:1/-1;color:var(--muted-foreground,#9ba9bb);font-size:11px}#token-panel [tabindex]:focus-visible{outline:2px solid var(--accent,#4e79a7);outline-offset:2px}#token-panel .tk-tip{display:none;position:fixed;z-index:99;max-width:320px;padding:8px 10px;background:#111820;color:#e6edf3;border:1px solid #465369;border-radius:6px;font-size:12px;line-height:1.5;box-shadow:0 8px 24px #0008;pointer-events:none}#token-panel details{margin-top:10px}#token-panel summary{cursor:pointer;color:var(--muted-foreground,#9ba9bb);font-size:12px}#token-panel .tk-color-note{margin:8px 0 0;font-size:11px}#token-panel .tk-stack-wrap{margin-top:4px}#token-panel #tk-stack-svg{display:block;width:100%;min-width:320px;height:auto}#token-panel .tk-stack-seg:focus-visible{outline:2px solid var(--accent,#58a6ff)}#token-panel .tk-stack-label{fill:var(--muted-foreground,#9ba9bb);font-size:10px}#token-panel .tk-stack-grid{stroke:var(--border,#30363d);stroke-width:1;stroke-opacity:.55}#token-panel .tk-chips{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0 0 10px;min-height:26px}#token-panel .tk-chip{display:inline-flex;gap:6px;align-items:center;background:#1c2330;border:1px solid #465369;border-radius:14px;padding:3px 10px;font-size:12px;color:#e6edf3}#token-panel .tk-chip button{background:transparent;border:0;color:#9ba9bb;cursor:pointer;font-size:12px;padding:0 2px;line-height:1}#token-panel .tk-chip button:hover{color:#e6edf3}#token-panel .tk-chip-label{font-size:11px;color:#9ba9bb}#token-panel .tk-chip-clear{border-radius:14px;padding:3px 10px;cursor:pointer;font-size:12px}#token-panel .tk-slice{cursor:pointer}#chHour svg,#chHourG svg,#chHeat svg{display:block;width:100%;height:auto;min-width:320px}#chHour,#chHourG{margin-bottom:8px}#chHour .tk-hour-sel,#chHeat .tk-heat-col-sel{pointer-events:none}#chHour .tk-hour-legend,#chHourG .tk-hour-legend{display:flex;flex-wrap:wrap;gap:4px 12px;margin:4px 0 10px;font-size:11px;color:var(--muted-foreground,#9ba9bb)}#chHour .tk-hl-item,#chHourG .tk-hl-item{display:inline-flex;align-items:center;gap:5px}#chHour .tk-hl-swatch,#chHourG .tk-hl-swatch{width:10px;height:10px;border-radius:2px;border:1px solid #465369}#chHour .tk-hl-name,#chHourG .tk-hl-name{color:var(--foreground,#e6edf3)}</style>
    <div class="tk-filters"><select id="tk-chain"><option value="all" selected>全部来源</option><option value="gateway">WorkBuddy 网关</option><option value="codex">ChatGPT / Codex</option></select><select id="tk-period"><option value="all">全部历史</option><option value="7">最近7天（截至来源最新日）</option><option value="30">最近30天（截至来源最新日）</option><option value="custom">自定义日期</option></select><input id="tk-from" type="date" aria-label="开始日期"><input id="tk-to" type="date" aria-label="结束日期"><input id="tk-model" placeholder="筛选模型"></div>
    <div class="tk-chips" id="tk-chips" role="group" aria-label="穿透选择"></div>
    <div class="kpis" id="tk-kpis"></div><p class="sub" id="tk-coverage"></p>
    <h3>各模型 Token 构成（已验证）</h3>
    <div id="tk-pie" class="tk-pie-wrap"><div class="tk-pie-chart"><svg id="tk-pie-svg" viewBox="0 0 240 240" role="img" aria-labelledby="tk-pie-title tk-pie-desc"></svg><p class="tk-empty" id="tk-pie-empty"></p></div><div class="tk-pie-side"><ul class="tk-legend" id="tk-legend"></ul><p class="sub" id="tk-source-note"></p><p class="sub tk-color-note" id="tk-color-note"></p></div></div>
    <p class="sub" id="tk-unverified"></p><div id="tk-tip" class="tk-tip" role="status" aria-live="polite"></div>
    <details id="tk-table-detail"><summary>展开数值明细表（核验与读屏）</summary><div class="tk-scroll"><table><thead><tr><th>模型 / 来源 · 归属依据</th><th>输入 Token</th><th>输出 Token</th><th>缓存读取</th><th>缓存写入</th><th>总 Token ↓</th><th>已验证 / 请求</th></tr></thead><tbody id="tk-models"></tbody></table></div></details>
    <h3 style="margin-top:20px">每日 Token 趋势<span id="tk-stack-scope">（全部模型）</span></h3><div class="tk-stack-wrap"><div id="tk-stack" class="tk-scroll"><svg id="tk-stack-svg" viewBox="0 0 720 240" role="img" aria-labelledby="tk-stack-title tk-stack-desc"></svg></div><p class="tk-empty" id="tk-stack-empty"></p></div>
    <p class="sub">缓存读写是输入的组成部分。缓存写入未采集时显示 —；请求模型不等于实际解析模型。总量仅累计已验证记录，未验证请求单列。点击饼图/图例设置模型（每日柱状图随之只显示该模型），点击堆叠柱分段设置日期+模型，点击柱背景设置日期，点击时段柱或热力图格设置小时；再次点击同一项取消。</p></section><script type="application/json" id="tk-data">"""+payload+"""</script><script>
    (()=>{const raw=JSON.parse(document.getElementById('tk-data').textContent),rows=Array.isArray(raw.rows)?raw.rows:[], $=id=>document.getElementById(id),fmt=v=>v==null?'—':v.toLocaleString('zh-CN');
    const NS='http://www.w3.org/2000/svg',keys=['input','output','cache_read','cache_write','total'];
    const DEFAULT_PALETTE=['var(--c1)','var(--c2)','var(--c3)','var(--c4)','var(--c5)','#e69f00','#56b4e9','#009e73','#cc79a7','#f0e442'];
    const escapeHtml=v=>{const s=document.createElement('span');s.textContent=String(v??'');return s.innerHTML};
    const svgEl=(tag,attrs,parent)=>{const e=document.createElementNS(NS,tag);for(const k in attrs)e.setAttribute(k,attrs[k]);if(parent)parent.appendChild(e);return e};
    const labelOf=kind=>kind==='resolved'?'实际解析模型':kind==='requested'?'请求模型（实际未确认）':'来源模型';
    const chainLabel=chain=>chain==='gateway'?'WorkBuddy 网关':chain==='codex'?'ChatGPT / Codex':String(chain??'未知来源');
    const keyOf=(c,m,k)=>k===undefined?JSON.stringify([c,m]):JSON.stringify([c,m,k]),rank=c=>c==='gateway'?0:c==='codex'?1:2;
    const palette=Array.isArray(raw.color_palette)&&raw.color_palette.length?raw.color_palette:DEFAULT_PALETTE;
    const colorAt=i=>{const n=Number(i);return palette[n]??`hsl(${Number.isFinite(n)?((Math.trunc(n)*47)%360+360)%360:0} 62% 52%)`};
    // Legacy fallback is derived from the FULL rows, never from the filtered slice.
    const fullModels=[...new Map(rows.filter(r=>r&&r.chain&&r.model).map(r=>[keyOf(r.chain,r.model),{chain:r.chain,model:r.model}])).values()].sort((a,b)=>rank(a.chain)-rank(b.chain)||String(a.model).localeCompare(String(b.model),'zh-CN'));
    const legacyMap=new Map(fullModels.map((m,i)=>[keyOf(m.chain,m.model),colorAt(i)]));
    const registry=new Map((Array.isArray(raw.color_registry)?raw.color_registry:[]).filter(e=>e&&e.chain&&e.model).map(e=>[keyOf(e.chain,e.model),e.color||colorAt(e.index)]));
    let legacyUsed=registry.size===0;
    function tokenColorOf(chain,model){const k=keyOf(chain,model);if(registry.has(k))return registry.get(k);legacyUsed=true;return legacyMap.get(k)||colorAt(fullModels.length)}
    const tip=$('tk-tip');
    function moveTip(x,y){if(!tip)return;const pad=12,r=tip.getBoundingClientRect();let px=x+pad,py=y+pad;if(px+r.width>innerWidth-8)px=Math.max(4,x-r.width-pad);if(py+r.height>innerHeight-8)py=Math.max(4,y-r.height-pad);tip.style.left=px+'px';tip.style.top=py+'px'}
    function showTip(html,x,y){if(!tip)return;tip.innerHTML=html;tip.style.display='block';moveTip(x,y)}
    function hideTip(){if(tip)tip.style.display='none'}
    function bindTip(e,html){e.addEventListener('mousemove',ev=>showTip(html,ev.clientX,ev.clientY));e.addEventListener('mouseleave',hideTip);e.addEventListener('focus',()=>{const r=e.getBoundingClientRect();showTip(html,r.left+r.width/2,r.top+r.height/2)});e.addEventListener('blur',hideTip)}
    function tipHtml(name,kind,agg,pct,extra){return '<b>'+escapeHtml(name)+'</b><br>'+escapeHtml(labelOf(kind))+'<br>总 Token（已验证） '+escapeHtml(fmt(agg.total))+'<br>输入（含缓存） '+escapeHtml(fmt(agg.input))+' · 输出 '+escapeHtml(fmt(agg.output))+'<br>缓存读取 '+escapeHtml(fmt(agg.cache_read))+' · 缓存写入 '+escapeHtml(fmt(agg.cache_write))+'<br>已验证 / 请求 '+escapeHtml(fmt(agg.verified))+' / '+escapeHtml(fmt(agg.requests))+' · 占比 '+escapeHtml(pct)+'%'+(extra?'<br>'+escapeHtml(extra):'')}
    function add(g,r){g.requests+=r.requests||0;g.verified+=r.verified||0;for(const k of keys)if(r[k]!=null)g[k]=(g[k]??0)+r[k];g.cache_read_known+=r.cache_read_known||0;g.cache_write_known+=r.cache_write_known||0;return g}
    const blank=()=>({requests:0,verified:0,input:null,output:null,cache_read:null,cache_write:null,total:null,cache_read_known:0,cache_write_known:0});
    function card(label,value){const e=document.createElement('div');e.className='kpi';const v=document.createElement('div');v.className='v';v.textContent=value;const k=document.createElement('div');k.className='k';k.textContent=label;e.append(v,k);return e}
    function niceMax(v){if(!(v>0))return 1;const p=Math.pow(10,Math.floor(Math.log10(v)));for(const m of [1,2,2.5,5,10])if(m*p>=v)return m*p;return 10*p}
    const positiveVerified=a=>a.verified>0&&a.total!=null&&a.total>0;
    function compact(v){if(v==null)return '—';if(Math.abs(v)>=1e6)return (v/1e6).toFixed(1).replace('.0','')+'M';if(Math.abs(v)>=1000)return (v/1000).toFixed(1).replace('.0','')+'k';return String(Math.round(v))}
    // ==== 唯一状态：sel 与 baseRows；所有图通过 rowsFor 取数 ====
    const sel={model:null,day:null,hour:null};
    let baseRows=[],scopeDays=[],scopeRange={start:null,end:null};
    const WD_ZH={0:'周日',1:'周一',2:'周二',3:'周三',4:'周四',5:'周五',6:'周六'},WD_ORDER=[1,2,3,4,5,6,0];
    const weekdayOf=day=>new Date(day+'T00:00:00Z').getUTCDay();
    const modelKeyOf=r=>keyOf(r.chain,r.model);
    function decodeModel(k){if(!k)return null;try{const a=JSON.parse(k);return Array.isArray(a)&&a.length>=2?{chain:a[0],model:a[1]}:null}catch(e){return null}}
    // skipModel/skipDay/skipHour: 该图不按此维度过滤（保留全貌，只做高亮）
    function rowsFor(o){o=o||{};const out=[];for(const r of baseRows){
      if(sel.model&&!o.skipModel&&modelKeyOf(r)!==sel.model)continue;
      if(sel.day&&!o.skipDay&&r.day!==sel.day)continue;
      if(sel.hour!=null&&!o.skipHour&&r.hour!==sel.hour)continue;
      out.push(r)}return out}
    function scopeLabel(){const p=[],m=decodeModel(sel.model);if(m)p.push(m.model);if(sel.day)p.push(sel.day);if(sel.hour!=null)p.push(String(sel.hour).padStart(2,'0')+'时');return p.length?p.join(' · '):'全量'}
    function refresh(){const chainFilter=$('tk-chain').value,all=rows.filter(r=>chainFilter==='all'||r.chain===chainFilter);
      const period=$('tk-period').value,days=all.map(r=>r.day).filter(Boolean).sort(),latest=days.at(-1);let a='',b='';
      if(period==='custom'){a=$('tk-from').value;b=$('tk-to').value}else if(period!=='all'&&latest){const d=new Date(latest+'T00:00:00Z');d.setUTCDate(d.getUTCDate()-Number(period)+1);a=d.toISOString().slice(0,10);b=latest}
      const query=$('tk-model').value.toLowerCase();
      baseRows=all.filter(r=>(!a||r.day>=a)&&(!b||r.day<=b)&&String(r.model).toLowerCase().includes(query));
      scopeDays=[...new Set(baseRows.map(r=>r.day).filter(Boolean))].sort();
      scopeRange={start:a||scopeDays[0]||null,end:b||scopeDays[scopeDays.length-1]||null};
      drawChips();drawKpis(chainFilter,a,b,latest);drawPie(chainFilter);drawTable();drawStack();renderLegacy()}
    // ==== 选择与取消（同一项再次点击即取消） ====
    function apply(patch){for(const k of ['model','day','hour'])if(k in patch)sel[k]=patch[k]===undefined?null:patch[k];refresh()}
    function select(patch){const p={};for(const k of ['model','day','hour'])if(k in patch){const v=patch[k];p[k]=(v!=null&&sel[k]===v)?null:v}apply(p)}
    function clearSel(){apply({model:null,day:null,hour:null})}
    function toggleModel(k){apply({model:sel.model===k?null:k})}
    function toggleHour(h){apply({hour:sel.hour===h?null:h})}
    function toggleDay(day){apply({day:sel.day===day?null:day})}
    function clickSegment(day,key){if(sel.day===day&&sel.model===key)apply({day:null,model:null});else apply({day:day,model:key})}
    function keyActivate(node,fn){node.addEventListener('keydown',ev=>{if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();fn()}})}
    // ==== 顶部穿透 chip ====
    function drawChips(){const box=$('tk-chips');if(!box)return;box.replaceChildren();
      const items=[],m=decodeModel(sel.model);
      if(m)items.push(['model',chainLabel(m.chain)+' · '+m.model]);
      if(sel.day)items.push(['day','日期 '+sel.day]);
      if(sel.hour!=null)items.push(['hour','小时 '+String(sel.hour).padStart(2,'0')+' 时']);
      const lbl=document.createElement('span');lbl.className='tk-chip-label';lbl.textContent=items.length?'穿透选择：':'未选择穿透（全量）';box.append(lbl);
      for(const [field,text] of items){const chip=document.createElement('span');chip.className='tk-chip';chip.dataset.field=field;const t=document.createElement('span');t.textContent=text;const btn=document.createElement('button');btn.type='button';btn.textContent='✕';btn.setAttribute('aria-label','取消 '+text);btn.addEventListener('click',()=>apply({[field]:null}));chip.append(t,btn);box.append(chip)}
      if(items.length){const clr=document.createElement('button');clr.type='button';clr.id='tk-clear';clr.className='tk-chip-clear';clr.textContent='清除穿透';clr.addEventListener('click',clearSel);box.append(clr)}}
    // ==== KPI（与饼图中心同源：rowsFor skipModel） ====
    function drawKpis(chainFilter,a,b,latest){const list=rowsFor({skipModel:true}),g=blank();for(const r of list)add(g,r);
      const cacheRate=g.input>0&&g.cache_read_known===g.verified&&g.verified>0?(100*g.cache_read/g.input).toFixed(1)+'%':'—';
      $('tk-kpis').replaceChildren(...[['已验证总 Token',fmt(g.total)],['输入 Token（含缓存）',fmt(g.input)],['输出 Token',fmt(g.output)],['缓存读取 Token',fmt(g.cache_read)],['缓存读取占输入',cacheRate],['未验证请求',fmt(g.requests-g.verified)]].map(([k,v])=>card(k,v)));
      $('tk-coverage').textContent='已验证 '+fmt(g.verified)+' / '+fmt(g.requests)+' 请求 · 覆盖 '+(g.requests?(100*g.verified/g.requests).toFixed(1)+'%':'—')+' · 数据范围 '+(a||scopeDays[0]||'—')+' 至 '+(b||latest||'—')+'；未验证不能视为 0 Token。';
      const unverified=list.reduce((s,r)=>s+Math.max(0,(r.requests||0)-(r.verified||0)),0);
      $('tk-unverified').textContent='未验证 '+fmt(unverified)+' 请求（Token 未知）'+(g.total>0?'；不计入占比与时段 Token 柱。':'；当前筛选无已验证 Token 可构成占比。')}
    // ==== 饼图 + 图例（点击设置/取消 model；不按 model 过滤） ====
    function drawPie(chainFilter){const list=rowsFor({skipModel:true}),models=new Map();
      for(const r of list){const k=keyOf(r.chain,r.model,r.model_kind);let e=models.get(k);if(!e){e={chain:r.chain,model:r.model,kind:r.model_kind,agg:blank()};models.set(k,e)}add(e.agg,r)}
      const allEntries=[...models.values()].sort((x,y)=>(y.agg.total??-1)-(x.agg.total??-1)||rank(x.chain)-rank(y.chain)||String(x.model).localeCompare(String(y.model),'zh-CN'));
      const entries=allEntries.filter(e=>e.agg.verified>0&&e.agg.total!=null&&e.agg.total>0);
      const total=entries.reduce((s,e)=>s+e.agg.total,0);
      legacyUsed=registry.size===0;
      const slices=entries.map(e=>({key:keyOf(e.chain,e.model),name:e.model,chain:e.chain,kind:e.kind,value:e.agg.total,agg:e.agg,color:tokenColorOf(e.chain,e.model),requested:e.kind==='requested'}));
      const svg=$('tk-pie-svg');svg.replaceChildren();
      const title=svgEl('title',{id:'tk-pie-title'},svg);title.textContent='各模型 Token 构成';
      const desc=svgEl('desc',{id:'tk-pie-desc'},svg);desc.textContent='按已验证总 Token 统计，未验证请求不计入扇区；点击扇区或图例设置模型穿透，再次点击取消；选中扇区加粗高亮。';
      const cx=120,cy=120,R=96,r0=60;
      $('tk-pie-empty').textContent=total>0?'':'所选条件下无可构成占比的已验证 Token';
      if(total>0){
      let start=-Math.PI/2,acc=0;
      slices.forEach((s,i)=>{const frac=s.value/total;let pct=(100*s.value/total).toFixed(1);if(i===slices.length-1)pct=(100-acc).toFixed(1);acc+=Number(pct);
      const active=sel.model===s.key,restOpacity=sel.model&&!active?0.45:1;
      const attrs={role:'img','tabindex':'0','cursor':'pointer','aria-label':chainLabel(s.chain)+' · '+s.name+'，占比 '+pct+'%，已验证 Token '+fmt(s.value)+(s.requested?'，请求模型（实际未确认）':'')+(active?'，已选中':'')+'；回车或空格切换选择',stroke:s.requested?'var(--foreground, #e6edf3)':'var(--card, #0d1117)','stroke-width':active?'4':(s.requested?'2':'1'),'fill-opacity':String(restOpacity),class:'tk-slice'+(active?' tk-slice-sel':'')};
      if(s.requested)attrs['stroke-dasharray']='5 3';
      let node;
      if(slices.length===1||frac>=0.9999){const ca=Object.assign({},attrs,{cx,cy,r:(R+r0)/2,fill:'none',stroke:s.color,'stroke-width':active?R-r0:R-r0-4});if(s.requested)ca['stroke-dasharray']='5 3';node=svgEl('circle',ca,svg);if(s.requested)svgEl('circle',{cx,cy,r:R+2,fill:'none',stroke:'var(--foreground, #e6edf3)','stroke-width':'2','stroke-dasharray':'5 3'},svg)}
      else{const end=start+frac*2*Math.PI,pt=(ang,rr)=>[cx+rr*Math.cos(ang),cy+rr*Math.sin(ang)],[x1,y1]=pt(start,R),[x2,y2]=pt(end,R),[x3,y3]=pt(end,r0),[x4,y4]=pt(start,r0),large=frac>0.5?1:0;node=svgEl('path',Object.assign({d:`M ${x1} ${y1} A ${R} ${R} 0 ${large} 1 ${x2} ${y2} L ${x3} ${y3} A ${r0} ${r0} 0 ${large} 0 ${x4} ${y4} Z`,fill:s.color},attrs),svg);start=end}
      bindTip(node,tipHtml(s.name,s.kind,s.agg,pct,active?'已选中 · 再次点击取消':'点击穿透：每日柱状图只看该模型'));
      node.addEventListener('click',()=>toggleModel(s.key));keyActivate(node,()=>toggleModel(s.key))
      })}
      const t1=svgEl('text',{x:cx,y:cy-4,'text-anchor':'middle',class:'tk-center-label'},svg);t1.textContent=scopeLabel()==='全量'?'已验证总 Token':'已验证总 Token · '+scopeLabel();
      const t2=svgEl('text',{x:cx,y:cy+16,'text-anchor':'middle',class:'tk-center-value'},svg);t2.textContent=fmt(total);
      const hasSel=!!(sel.model||sel.day||sel.hour!=null);
      if(hasSel){const reset=svgEl('circle',{cx,cy,r:r0-4,fill:'transparent',class:'tk-pie-reset',role:'button',tabindex:'0','aria-label':'返回总览：清除全部穿透'},svg);reset.style.cursor='pointer';reset.addEventListener('click',clearSel);keyActivate(reset,clearSel);
        const hint=svgEl('text',{x:cx,y:cy+34,'text-anchor':'middle',class:'tk-center-hint','pointer-events':'none'},svg);hint.textContent='↺ 点此返回总览'}
      const legend=$('tk-legend');legend.replaceChildren();
      if(entries.length>1){const note=document.createElement('li');note.className='tk-legend-note';note.textContent='饼图共 '+entries.length+' 个模型（每个扇区 = 一个模型）；点扇区或图例穿透，点饼心返回总览。';legend.append(note)}
      for(const e of allEntries){const k=keyOf(e.chain,e.model),active=sel.model===k;
        const li=document.createElement('li');li.className='tk-legend-item'+(e.kind==='requested'?' requested':'')+(active?' selected':'');li.setAttribute('role','button');li.setAttribute('tabindex','0');li.setAttribute('aria-pressed',active?'true':'false');
        const sw=document.createElement('span');sw.className='tk-swatch';sw.style.background=tokenColorOf(e.chain,e.model);const name=document.createElement('span'),nm=String(e.model);name.className='tk-legend-name';name.textContent=nm.length>22?nm.slice(0,21)+'…':nm;name.title=nm;name.setAttribute('aria-label',nm);
        const meta=document.createElement('small');meta.textContent=chainLabel(e.chain)+' · '+labelOf(e.kind)+' · '+fmt(e.agg.total)+' · '+(total>0&&e.agg.total>0?(100*e.agg.total/total).toFixed(1)+'%':'—')+' · '+fmt(e.agg.verified)+'/'+fmt(e.agg.requests);
        const tx=document.createElement('span');tx.append(name,document.createElement('br'),meta);li.append(sw,tx);legend.append(li);
        const act=()=>toggleModel(k);li.addEventListener('click',act);keyActivate(li,act)}
      $('tk-color-note').textContent=legacyUsed?'配色：legacy fallback（旧快照按全量行顺序推导，与当前筛选无关）':'配色：color_registry（按 chain + model 稳定取色，所有 Token 图共用）';
      const sourceModels={gateway:new Set(),codex:new Set()};let cxUnverified=0,cxVerified=0;
      for(const r of list){if(sourceModels[r.chain])sourceModels[r.chain].add(r.model);if(r.chain==='codex'){cxUnverified+=Math.max(0,(r.requests||0)-(r.verified||0));cxVerified+=r.verified||0}}
      $('tk-source-note').textContent=chainFilter==='all'
        ?'全部来源：WorkBuddy 网关 '+sourceModels.gateway.size+' 个模型 · ChatGPT / Codex '+sourceModels.codex.size+' 个模型'+(sourceModels.codex.size?'（'+[...sourceModels.codex].join('、')+'）':'')+(sourceModels.codex.size&&!cxVerified?'；codex 模型当前仅列入未验证清单，不进入饼图扇区':'')+'；2026-11-29 起来的 codex 用量来自 Hermes 会话账本，更早历史来自 CC Switch。'
        :'当前来源：'+chainLabel(chainFilter)+'；切换「全部来源」可与另一条链的模型同列查看。'}
    // ==== 明细表（全过滤：model + day + hour） ====
    function drawTable(){const list=rowsFor({}),models=new Map();
      for(const r of list){const k=keyOf(r.chain,r.model,r.model_kind);let e=models.get(k);if(!e){e={chain:r.chain,model:r.model,kind:r.model_kind,agg:blank()};models.set(k,e)}add(e.agg,r)}
      const sorted=[...models.values()].sort((x,y)=>(y.agg.total??-1)-(x.agg.total??-1)||rank(x.chain)-rank(y.chain)||String(x.model).localeCompare(String(y.model),'zh-CN'));
      const mx=sorted[0]?.[1]||sorted[0],maxTotal=mx&&mx.agg.total?mx.agg.total:1;
      const frag=document.createDocumentFragment();
      for(const e of sorted){const tr=document.createElement('tr'),first=document.createElement('td'),s=document.createElement('small');first.textContent=e.model;s.textContent=chainLabel(e.chain)+' · '+labelOf(e.kind);first.append(s);tr.append(first);
        for(const field of keys){const td=document.createElement('td');td.textContent=fmt(e.agg[field]);if(field==='total'&&e.agg.total!=null){const bar=document.createElement('span');bar.className='tk-bar';bar.style.width=Math.max(0,Math.min(70,70*e.agg.total/maxTotal))+'px';td.prepend(bar)}tr.append(td)}
        const cov=document.createElement('td');cov.textContent=fmt(e.agg.verified)+' / '+fmt(e.agg.requests);tr.append(cov);frag.append(tr)}
      $('tk-models').replaceChildren(frag)}
    // ==== 每日堆叠（全量日期；段=day+model，背景=day；选中日只高亮） ====
    function drawStack(){const svg=$('tk-stack-svg'),host=$('tk-stack');if(!svg||!host)return;svg.replaceChildren();
      const stackScope=decodeModel(sel.model),scopeEl=$('tk-stack-scope');if(scopeEl)scopeEl.textContent=stackScope?'（'+chainLabel(stackScope.chain)+' · '+stackScope.model+'）':'（全部模型）';
      const list=rowsFor({skipDay:true,skipHour:true}),dayModel=new Map();
      for(const r of list){let dm=dayModel.get(r.day);if(!dm){dm=new Map();dayModel.set(r.day,dm)}const k=keyOf(r.chain,r.model,r.model_kind);let e=dm.get(k);if(!e){e={chain:r.chain,model:r.model,kind:r.model_kind,key:keyOf(r.chain,r.model),agg:blank()};dm.set(k,e)}add(e.agg,r)}
      const seen=new Map();for(const dm of dayModel.values())for(const e of dm.values()){const k=keyOf(e.chain,e.model,e.kind);if(!seen.has(k))seen.set(k,e)}
      const allEntries=[...seen.values()];
      allEntries.sort((x,y)=>(y.agg.total??-1)-(x.agg.total??-1)||rank(x.chain)-rank(y.chain)||String(x.model).localeCompare(String(y.model),'zh-CN'));
      const title=svgEl('title',{id:'tk-stack-title'},svg);title.textContent='每日 Token 趋势（日期 × 模型堆叠）';
      const desc=svgEl('desc',{id:'tk-stack-desc'},svg);desc.textContent='X 轴日期升序从左到右，每日一柱按模型身份分段；仅计已验证正总 Token，未验证日不画零高柱。点击分段设置日期+模型，点击柱背景设置日期，再次点击取消。';
      const days=[...dayModel.keys()].filter(Boolean).sort();
      if(!days.length){$('tk-stack-empty').textContent='所选条件下无 Token 观测记录';return}
      const H=240,ml=56,mr=12,mt=12,mb=30,w=Math.max(host.clientWidth||720,360),pw=w-ml-mr,ph=H-mt-mb;
      svg.setAttribute('viewBox','0 0 '+w+' '+H);
      const order=new Map(allEntries.map((e,i)=>[keyOf(e.chain,e.model,e.kind),i]));
      const perDay=days.map(day=>{const entries=[...dayModel.get(day).values()];
        const segs=entries.filter(e=>positiveVerified(e.agg)).sort((a,b)=>(order.get(keyOf(a.chain,a.model,a.kind))??1e9)-(order.get(keyOf(b.chain,b.model,b.kind))??1e9));
        return {day,segs,value:segs.reduce((s,e)=>s+e.agg.total,0),unverified:entries.reduce((s,e)=>s+Math.max(0,e.agg.requests-e.agg.verified),0)}});
      const maxV=niceMax(Math.max(1,...perDay.map(d=>d.value))),yV=v=>mt+ph-(v/maxV)*ph;
      for(let i=0;i<=4;i++){const v=maxV*i/4,yy=yV(v);svgEl('line',{x1:ml,x2:ml+pw,y1:yy,y2:yy,class:'tk-stack-grid'},svg);const t=svgEl('text',{x:ml-6,y:yy+4,'text-anchor':'end','font-size':10,fill:'var(--muted-foreground,#9ba9bb)'},svg);t.textContent=fmt(Math.round(v))}
      svgEl('line',{x1:ml,x2:ml+pw,y1:mt+ph,y2:mt+ph,stroke:'var(--foreground,#e6edf3)','stroke-width':1},svg);
      const n=perDay.length,band=pw/n,bw=Math.max(band*0.72,1.5),step=Math.max(1,Math.ceil(n/10));
      perDay.forEach((d,i)=>{
        const x=ml+band*i+(band-bw)/2,y0=mt+ph;let acc=0;
        if(sel.day===d.day)svgEl('rect',{x:ml+band*i,y:mt,width:band,height:ph,fill:'var(--accent,#4e79a7)','fill-opacity':'0.12','pointer-events':'none',class:'tk-stack-day-sel'},svg);
        const dayTip='<b>'+escapeHtml(d.day)+'</b>'+(sel.day===d.day?' · 已选中日期':'')+'<br>'+(d.value>0?'合计 Token（已验证） '+escapeHtml(fmt(d.value))+'<br>':'')+d.segs.map(e=>escapeHtml(e.model)+' · '+escapeHtml(labelOf(e.kind))+' '+escapeHtml(fmt(e.agg.total))).join('<br>')+(d.segs.length?'<br>':'')+(d.unverified?'未验证 '+escapeHtml(fmt(d.unverified))+' 请求 · Token 未知':'无未验证请求')+(d.value>0?'':'<br>仅未验证请求，不绘制零高柱')+'<br>点击柱背景设置日期';
        const hit=svgEl('rect',{x:ml+band*i,y:mt,width:band,height:ph,fill:'transparent',role:'button',tabindex:'0','aria-label':d.day+' 点击设置日期'},svg);hit.style.cursor='pointer';bindTip(hit,dayTip);hit.addEventListener('click',()=>toggleDay(d.day));keyActivate(hit,()=>toggleDay(d.day));
        for(const e of d.segs){const y1=yV(acc),y2=yV(acc+e.agg.total),req=e.kind==='requested',active=sel.day===d.day&&sel.model===keyOf(e.chain,e.model);
          const attrs={x,y:y2,width:bw,height:Math.max(y1-y2,0.5),fill:tokenColorOf(e.chain,e.model),rx:0,'fill-opacity':active?1:0.9,class:'tk-stack-seg',role:'button',tabindex:'0','aria-label':d.day+' '+e.model+' '+labelOf(e.kind)+' '+fmt(e.agg.total)+' Token，点击设置日期+模型'};
          if(req){attrs.stroke='var(--foreground,#e6edf3)';attrs['stroke-width']='1';attrs['stroke-dasharray']='3 2'}
          if(active){attrs.stroke='var(--accent,#4e79a7)';attrs['stroke-width']='2.5';attrs['stroke-dasharray']='none'}
          const seg=svgEl('rect',attrs,svg);seg.style.cursor='pointer';
          bindTip(seg,'<b>'+escapeHtml(d.day)+'</b><br>'+escapeHtml(e.model)+' · '+escapeHtml(labelOf(e.kind))+'<br>Token（已验证） '+escapeHtml(fmt(e.agg.total))+'<br>已验证 / 请求 '+escapeHtml(fmt(e.agg.verified))+' / '+escapeHtml(fmt(e.agg.requests))+(active?'<br>已选中 · 再次点击取消':'<br>点击设置日期+模型'));
          const act=()=>clickSegment(d.day,e.key);seg.addEventListener('click',act);keyActivate(seg,act);
          acc+=e.agg.total}
        if(!acc)svgEl('line',{x1:x,y1:y0,x2:x+bw,y2:y0,stroke:'var(--muted-foreground,#9ba9bb)','stroke-width':1.5},svg);
        if(i%step===0||i===n-1){const t=svgEl('text',{x:x+bw/2,y:mt+ph+16,'text-anchor':'middle',class:'tk-stack-label'},svg);t.textContent=d.day.slice(5)}});
      const gwStart=raw.gw_start;
      if(gwStart&&$('tk-chain').value==='gateway'){const gi=days.indexOf(gwStart);
        if(gi>=0){const gx=ml+band*gi+band/2;
          const gl=svgEl('line',{x1:gx,x2:gx,y1:mt,y2:mt+ph,stroke:'var(--muted-foreground,#9ba9bb)','stroke-width':1,'stroke-dasharray':'3 3',class:'tk-gw-start-line',role:'img',tabindex:'0','aria-label':'网关接入日 '+gwStart},svg);
          svgEl('title',{},gl).textContent='网关链接入日：此前未采集，非零用量';
          bindTip(gl,'网关链接入日：此前未采集，非零用量');
          svgEl('text',{x:gx+4,y:mt+10,'font-size':10,fill:'var(--muted-foreground,#9ba9bb)',class:'tk-gw-start-label'},svg).textContent='网关接入'}}
      $('tk-stack-empty').textContent=perDay.some(d=>d.value>0)?'':'所选日期仅有未验证请求（Token 未知）；不绘制零高柱'}
    // ==== 图6/图7: 每小时柱（请求次数 / 已验证 Token），按模型堆叠；点击设置 hour ====
    function segVal(e,mode){return mode==='req'?e.requests:e.tokens}
    function segSort(a,b,mode){return segVal(b,mode)-segVal(a,mode)||rank(a.chain)-rank(b.chain)||String(a.model).localeCompare(String(b.model),'zh-CN')}
    function drawHourBands(hostId,mode){const host=$(hostId);if(!host)return;host.replaceChildren();
      const isReq=mode==='req',list=rowsFor({skipHour:true}),buckets=[];
      for(let h=0;h<24;h++)buckets.push({total:0,unverified:0,models:new Map()});
      for(const r of list){if(typeof r.hour!=='number'||r.hour<0||r.hour>23)continue;
        const b=buckets[r.hour],k=modelKeyOf(r);let m=b.models.get(k);
        if(!m){m={chain:r.chain,model:r.model,value:0,requests:0,tokens:0};b.models.set(k,m)}
        m.requests+=r.requests||0;if(r.total!=null&&r.total>0)m.tokens+=r.total;
        if(isReq)b.total+=r.requests||0;else{if(r.total!=null&&r.total>0)b.total+=r.total;else b.unverified+=Math.max(0,(r.requests||0)-(r.verified||0))}}
      const W=Math.max(host.clientWidth||640,360),H=210,ml=72,mr=14,mt=16,mb=34,pw=W-ml-mr,ph=H-mt-mb;
      const svg=svgEl('svg',{viewBox:'0 0 '+W+' '+H,role:'img','aria-labelledby':hostId+'-title '+hostId+'-desc'},host);
      const unit=isReq?'请求次数':'已验证 Token';
      svgEl('title',{id:hostId+'-title'},svg).textContent='每小时'+unit+'（按模型堆叠）';
      svgEl('desc',{id:hostId+'-desc'},svg).textContent=(isReq?'每根柱 = 1 小时的请求次数，按（来源链, 模型）堆叠上色；点击柱设置小时筛选。':'每根柱 = 1 小时的已验证 Token，按（来源链, 模型）堆叠上色；未验证请求不计入柱高；点击柱设置小时筛选。');
      const maxV=niceMax(Math.max(1,...buckets.map(b=>b.total))),yV=v=>mt+ph-(v/maxV)*ph;
      for(let i=0;i<=4;i++){const v=maxV*i/4,yy=yV(v);svgEl('line',{x1:ml,x2:ml+pw,y1:yy,y2:yy,stroke:'var(--border,#30363d)','stroke-width':1,'stroke-opacity':'0.55'},svg);svgEl('text',{x:ml-6,y:yy+4,'text-anchor':'end','font-size':10,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent=fmt(Math.round(v))}
      svgEl('line',{x1:ml,x2:ml+pw,y1:mt+ph,y2:mt+ph,stroke:'var(--foreground,#e6edf3)','stroke-width':1},svg);
      const band=pw/24,bw=Math.max(band*0.68,2);
      if(sel.hour!=null)svgEl('rect',{x:ml+band*sel.hour,y:mt,width:band,height:ph,fill:'var(--accent,#4e79a7)','fill-opacity':'0.14',stroke:'var(--accent,#4e79a7)','stroke-width':1,class:'tk-hour-sel'},svg);
      buckets.forEach((b,h)=>{const x=ml+band*h+(band-bw)/2;
        const hit=svgEl('rect',{x:ml+band*h,y:mt,width:band,height:ph,fill:'transparent',role:'button',tabindex:'0','aria-label':String(h).padStart(2,'0')+' 时 点击设置小时筛选'},svg);hit.style.cursor='pointer';
        const setH=()=>toggleHour(h);
        const segs=[...b.models.values()].filter(e=>segVal(e,mode)>0).sort((p,q)=>segSort(p,q,mode));
        const breakdown=segs.slice(0,6).map(e=>escapeHtml(e.model)+' '+escapeHtml(fmt(segVal(e,mode)))).join('<br>')+(segs.length>6?'<br>其他 '+(segs.length-6)+' 个模型':'');
        bindTip(hit,'<b>'+String(h).padStart(2,'0')+':00–'+String(h).padStart(2,'0')+':59</b>'+(sel.hour===h?' · 已选中小时':'')+'<br>'+unit+' <b>'+escapeHtml(fmt(b.total))+'</b>'+(isReq?'':'<br>未验证请求 '+escapeHtml(fmt(b.unverified)))+(breakdown?'<br>'+breakdown:'')+'<br>点击设置小时');
        hit.addEventListener('click',setH);keyActivate(hit,setH);
        if(b.total>0){let acc=0;for(const e of segs){const v=segVal(e,mode),y1=yV(acc),y2=yV(acc+v);svgEl('rect',{x,y:y2,width:bw,height:Math.max(y1-y2,0.5),fill:tokenColorOf(e.chain,e.model),'fill-opacity':'0.9',class:'tk-hour-seg'},svg);acc+=v}}
        else svgEl('line',{x1:x,y1:mt+ph,x2:x+bw,y2:mt+ph,stroke:'var(--muted-foreground,#9ba9bb)','stroke-width':1},svg);
        if(h%2===0)svgEl('text',{x:x+bw/2,y:mt+ph+15,'text-anchor':'middle','font-size':10,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent=String(h).padStart(2,'0')});
      svgEl('text',{x:ml,y:mt+ph+29,'font-size':10,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent=(isReq?'请求次数含未验证请求':'仅累计已验证 Token，未验证请求不补 0')+' · 颜色 = 来源链 + 模型 · 点击柱设置小时';
      if(!list.length||buckets.every(b=>!b.total))svgEl('text',{x:ml+pw/2,y:mt+ph/2,'text-anchor':'middle','font-size':12,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent='所选条件下无'+(isReq?'请求':'已验证 Token')+'记录';
      const legend=$(hostId+'Legend');
      if(legend){const totals=new Map();for(const b of buckets)for(const m of b.models.values()){const k=keyOf(m.chain,m.model);const e=totals.get(k);if(e)e.value+=segVal(m,mode);else totals.set(k,{chain:m.chain,model:m.model,value:segVal(m,mode)})}
        const top=[...totals.values()].filter(x=>x.value>0).sort((a,b)=>b.value-a.value||rank(a.chain)-rank(b.chain)||String(a.model).localeCompare(String(b.model),'zh-CN')).slice(0,12);
        legend.replaceChildren(...top.map(x=>{const s=document.createElement('span');s.className='tk-hl-item';const sw=document.createElement('span');sw.className='tk-hl-swatch';sw.style.background=tokenColorOf(x.chain,x.model);const n=document.createElement('span');n.className='tk-hl-name';n.textContent=x.model;const v=document.createElement('span');v.textContent=fmt(x.value);s.append(sw,n,v);return s}));
        if(!top.length)legend.textContent='所选条件下无模型用量';
        else if(totals.size>top.length){const more=document.createElement('span');more.textContent='另有 '+(totals.size-top.length)+' 个模型（悬停柱查看）';legend.append(more)}}
    }
    function heatTip(wd,h,c,mean,n){let top='';
      if(c&&c.models.size){const arr=[...c.models.entries()].sort((a,b)=>b[1]-a[1]),dm=decodeModel(arr[0][0]);
        top='<br>top 模型 '+escapeHtml(dm?dm.model:String(arr[0][0]))+' '+escapeHtml(fmt(arr[0][1]))+' Token'+(c.total>0?'（'+(100*arr[0][1]/c.total).toFixed(1)+'%）':'')+(arr.length>1?'<br>共 '+arr.length+' 个模型':'')}
      return '<b>'+escapeHtml(WD_ZH[wd])+' '+String(h).padStart(2,'0')+':00–'+String(h).padStart(2,'0')+':59</b>'+(sel.hour===h?' · 已选中小时':'')+'<br>总 Token '+escapeHtml(fmt(c?c.total:0))+'<br>日均 Token <b>'+escapeHtml(fmt(Math.round(mean)))+'</b>/天'+(n?'（统计期间该星期出现 '+n+' 次）':'')+'<br>请求数 '+escapeHtml(fmt(c?c.requests:0))+top+'<br>点击设置小时'}
    function drawHeat(){const host=$('chHeat');if(!host)return;host.replaceChildren();
      const list=rowsFor({skipDay:true,skipHour:true}),occ={},cells=new Map();let totalDays=0;
      const start=scopeRange.start,end=scopeRange.end;
      if(start&&end){const d=new Date(start+'T00:00:00Z'),endD=new Date(end+'T00:00:00Z');for(;d<=endD;d.setUTCDate(d.getUTCDate()+1)){occ[d.getUTCDay()]=(occ[d.getUTCDay()]||0)+1;totalDays++}}
      else for(const day of scopeDays){const wd=weekdayOf(day);occ[wd]=(occ[wd]||0)+1;totalDays++}
      for(const r of list){if(typeof r.hour!=='number'||!r.day)continue;
        const wd=weekdayOf(r.day),key=wd+'-'+r.hour;let c=cells.get(key);
        if(!c){c={total:0,requests:0,models:new Map()};cells.set(key,c)}
        c.requests+=r.requests||0;
        if(r.total!=null&&r.total>0){c.total+=r.total;const mk=modelKeyOf(r);c.models.set(mk,(c.models.get(mk)||0)+r.total)}}
      const W=Math.max(host.clientWidth||720,360),rowH=26,top=22,legendH=56,totalW=96,ml=92,mr=10,H=top+7*rowH+legendH,pw=W-ml-mr,gw=pw-totalW,cw=gw/24;
      const svg=svgEl('svg',{viewBox:'0 0 '+W+' '+H,role:'img','aria-labelledby':'tk-heat-title tk-heat-desc'},host);
      svgEl('title',{id:'tk-heat-title'},svg).textContent='星期 × 小时 日均 Token 热力图';
      svgEl('desc',{id:'tk-heat-desc'},svg).textContent='每格 = 星期几 × 小时的日均已验证 Token（该星期合计 ÷ 统计期间该星期出现次数），右侧 = 该星期日均 Token；点击格设置小时筛选，选中小时列与选中日所在行高亮。';
      const selWd=sel.day?weekdayOf(sel.day):null;
      WD_ORDER.forEach((wd,ri)=>{if(selWd===wd)svgEl('rect',{x:0,y:top+rowH*ri,width:W,height:rowH,fill:'var(--accent,#4e79a7)','fill-opacity':'0.10','pointer-events':'none',class:'tk-heat-row-sel'},svg)});
      if(sel.hour!=null)svgEl('rect',{x:ml+cw*sel.hour,y:top,width:cw,height:rowH*7,fill:'var(--accent,#4e79a7)','fill-opacity':'0.16',stroke:'var(--accent,#4e79a7)','stroke-width':1,class:'tk-heat-col-sel'},svg);
      for(let h=0;h<24;h+=2)svgEl('text',{x:ml+cw*h+cw/2,y:10,'text-anchor':'middle','font-size':10,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent=String(h).padStart(2,'0');
      svgEl('text',{x:ml+gw+totalW/2,y:10,'text-anchor':'middle','font-size':10,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent='星期日均 Token';
      const means=[];let maxV=0.01;
      WD_ORDER.forEach(wd=>{const n=occ[wd]||0,row=[];for(let h=0;h<24;h++){const c=cells.get(wd+'-'+h),tot=c?c.total:0,v=n?tot/n:tot;row.push(v);if(v>maxV)maxV=v}means.push(row)});
      WD_ORDER.forEach((wd,ri)=>{const y=top+rowH*ri,n=occ[wd]||0;
        svgEl('text',{x:ml-8,y:y+rowH/2+4,'text-anchor':'end','font-size':11,fill:'var(--foreground,#e6edf3)'},svg).textContent=WD_ZH[wd]+(n>1?' ('+n+'天)':'');
        let rowTotal=0;
        for(let h=0;h<24;h++){const mean=means[ri][h],t=maxV>0?mean/maxV:0,c=cells.get(wd+'-'+h);
          if(c)rowTotal+=c.total;
          if(!n&&!c)svgEl('rect',{x:ml+cw*h+1,y:y+1.5,width:Math.max(cw-2,1),height:rowH-3,fill:'none',stroke:'var(--border,#30363d)','stroke-width':0.5,rx:2.5},svg);
          else{const rect=svgEl('rect',{x:ml+cw*h+1,y:y+1.5,width:Math.max(cw-2,1),height:rowH-3,fill:'var(--accent,#4e79a7)',rx:2.5,'fill-opacity':String(mean>0?0.1+0.9*t:0.05),stroke:mean>0?'none':'var(--border,#30363d)','stroke-width':0.5,role:'button',tabindex:'0','aria-label':WD_ZH[wd]+' '+String(h).padStart(2,'0')+' 时 日均 Token '+Math.round(mean)},svg);
            rect.style.cursor='pointer';bindTip(rect,heatTip(wd,h,c,mean,n));
            const setH=()=>toggleHour(h);rect.addEventListener('click',setH);keyActivate(rect,setH)}
          if(cw>=26&&mean>0)svgEl('text',{x:ml+cw*h+cw/2,y:y+rowH/2+3.5,'text-anchor':'middle','font-size':9,'font-weight':'600',fill:t>0.55?'#fff':'var(--foreground,#e6edf3)','pointer-events':'none'},svg).textContent=compact(mean)}
        const dayMean=n?rowTotal/n:rowTotal;
        svgEl('text',{x:ml+gw+totalW/2,y:y+rowH/2+4,'text-anchor':'middle','font-size':11,'font-weight':'600',fill:'var(--foreground,#e6edf3)'},svg).textContent=compact(dayMean);
        bindTip(svgEl('rect',{x:ml+gw+2,y:y,width:totalW-4,height:rowH,fill:'transparent'},svg),'<b>'+escapeHtml(WD_ZH[wd])+' 全天</b><br>该星期日均已验证 Token <b>'+escapeHtml(fmt(Math.round(dayMean)))+'</b>'+(n?' · 统计期间出现 '+n+' 次':' · 统计期间未出现')+'<br>合计 '+escapeHtml(fmt(Math.round(rowTotal)))+' Token')});
      const ly=top+7*rowH+8,defs=svgEl('defs',{},svg),grad=svgEl('linearGradient',{id:'tk-heat-grad',x1:'0',y1:'0',x2:'1',y2:'0'},defs);
      svgEl('stop',{offset:'0','stop-color':'var(--accent,#4e79a7)','stop-opacity':'0.1'},grad);
      svgEl('stop',{offset:'1','stop-color':'var(--accent,#4e79a7)','stop-opacity':'1'},grad);
      svgEl('rect',{x:ml,y:ly,width:200,height:9,fill:'url(#tk-heat-grad)',rx:2},svg);
      svgEl('text',{x:ml,y:ly+22,'font-size':10,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent='0';
      svgEl('text',{x:ml+100,y:ly+22,'text-anchor':'middle','font-size':10,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent='约 '+compact(maxV/2);
      svgEl('text',{x:ml+200,y:ly+22,'text-anchor':'end','font-size':10,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent='最深 '+compact(maxV);
      svgEl('text',{x:ml+212,y:ly+22,'font-size':10,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent='Token/天（日均）';
      svgEl('text',{x:ml,y:ly+38,'font-size':10,fill:'var(--foreground,#e6edf3)'},svg).textContent=totalDays?'统计期间 '+(scopeRange.start||'—')+' ~ '+(scopeRange.end||'—')+'（共 '+totalDays+' 天，每行 = 该星期日均 Token）':'暂无数据';
      if(!list.length)svgEl('text',{x:ml+pw/2,y:top+rowH*3.5,'text-anchor':'middle','font-size':12,fill:'var(--muted-foreground,#9ba9bb)'},svg).textContent='所选条件下无已验证 Token 记录'}
    // ==== 对外联动 API：图6/图7/热力图由本模块统一绘制，usage_charts.renderAll 只调用它 ====
    function renderLegacy(){drawHourBands('chHour','req');drawHourBands('chHourG','token');drawHeat()}
    window.TK={rowsFor,sel,select,clear:clearSel,colorOf:tokenColorOf,labelOf,modelKey:keyOf,renderLegacy};
    for(const id of ['tk-chain','tk-period','tk-from','tk-to','tk-model']){const node=$(id);if(node)node.addEventListener('input',()=>refresh())}
    let rt;addEventListener('resize',()=>{clearTimeout(rt);rt=setTimeout(()=>refresh(),150)});
    refresh()})();
    </script>"""
