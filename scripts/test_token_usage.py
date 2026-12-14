import json,sqlite3,sys,tempfile,unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent/"usage_etl"))
import token_usage as t
import etl_behavior_ledger as etl
import usage_charts

BJ = timezone(timedelta(hours=8))


def ts(day, hour):
    """'2026-12-10', 9 → 该 UTC+8 时段的 epoch 秒（取整点后 30 分）。"""
    year, month, date = (int(part) for part in day.split("-"))
    return datetime(year, month, date, hour, 30, tzinfo=BJ).timestamp()


def contract_row(chain, model, kind="resolved", day="2026-01-01", verified=1, total=10):
    return {"day":day,"hour":9,"chain":chain,"model":model,"model_kind":kind,"requests":1,
            "verified":verified,"input":total,"output":0,"cache_read":0,"cache_write":None,
            "total":total,"cache_read_known":verified,"cache_write_known":0}

class TokenUsageTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        etl.init_ledger(self.db)
        self.addCleanup(self.db.close)
    def request(self,rid,chain="gateway",model="auto",resolved=None):
        self.db.execute("""INSERT INTO requests(request_id,created_ts,model,chain,resolved_model)
            VALUES (?,1760000000,?,?,?)""",(rid,model,chain,resolved))
    def test_gateway_inclusive_and_missing_and_conflict(self):
        for rid in ("valid","missing","conflict","bad_cache","zero"):self.request(rid,resolved="model-x")
        rows=[t.gateway_observation("valid",1760000000,{"inputTokens":100,"outputTokens":20,"cachedTokens":80,"totalTokens":120}),
              t.gateway_observation("missing",1760000000,{"credit":4}),
              t.gateway_observation("conflict",1760000000,{"inputTokens":100,"outputTokens":20,"totalTokens":121}),
              t.gateway_observation("bad_cache",1760000000,{"inputTokens":10,"outputTokens":2,"cachedTokens":11}),
              t.gateway_observation("zero",1760000000,{"inputTokens":0,"outputTokens":0,"cachedTokens":0,"totalTokens":0})]
        t.save(self.db,rows);t.save(self.db,rows)
        a=t.load(self.db)["rows"][0]
        self.assertEqual((a["requests"],a["verified"],a["input"],a["output"],a["cache_read"],a["total"]),(5,2,100,20,80,120))
        self.assertIsNone(a["cache_write"])
    def test_legacy_unobserved_not_zero_and_missing_does_not_overwrite(self):
        self.request("a");self.request("b",resolved="real")
        t.save(self.db,[t.gateway_observation("b",1760000000,{"inputTokens":10,"outputTokens":2})])
        t.save(self.db,[t.gateway_observation("b",1760000000,{})])
        a=t.load(self.db)["rows"]
        self.assertEqual(len(a),2)
        x=next(r for r in a if r["model_kind"]=="requested");self.assertIsNone(x["total"]);self.assertEqual(x["verified"],0)
        self.assertEqual(next(r for r in a if r["model_kind"]=="resolved")["total"],12)
    def test_cc_switch_semantics_and_cross_source(self):
        for rid in ("inclusive","fresh","legacy","zero","bad"):self.request(rid,"codex","same")
        self.request("gateway","gateway","same","same")
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"cc.db"
            with sqlite3.connect(p) as c:
                c.execute("CREATE TABLE proxy_request_logs(request_id,created_at,input_tokens,output_tokens,cache_read_tokens,cache_creation_tokens,input_token_semantics)")
                c.executemany("INSERT INTO proxy_request_logs VALUES (?,1760000000,?,?,?,?,?)",[
                    ("inclusive",100,20,80,10,1),("fresh",10,20,80,10,2),("legacy",100,20,80,10,0),("zero",0,0,0,0,1),("bad",5,1,6,0,1)])
            t.save(self.db,t.codex_observations(p))
        t.save(self.db,[t.gateway_observation("gateway",1760000000,{"inputTokens":100,"outputTokens":20,"cachedTokens":80})])
        a=t.summarize(t.load(self.db));self.assertEqual(a["codex"]["total"],240);self.assertEqual(a["codex"]["verified"],2)
        self.assertEqual(a["gateway"]["total"],120);self.assertEqual(a["codex"]["cache_write"],20)
    def test_no_source_table_and_injection_safe(self):
        self.request("x",model="</script><script>alert(1)</script>__DATA__")
        a=t.load(self.db)["rows"][0];self.assertIsNone(a["total"])
        page=usage_charts.render_html(usage_charts.build_payload(usage_charts.load(self.db)))
        self.assertIn("Token 用量分析",page);self.assertNotIn("</script><script>alert(1)</script>",page)
    def test_only_existing_same_chain_records(self):
        self.request("a","codex","model")
        t.save(self.db,[t.gateway_observation("a",1760000000,{"inputTokens":1,"outputTokens":2})])
        self.assertEqual(self.db.execute("SELECT count(*) FROM token_observations").fetchone()[0],0)

    def test_color_registry_order_is_stable_across_row_order(self):
        rows=[contract_row("gateway",m) for m in ("zeta","alpha","mid")]
        rows+=[contract_row("codex",m) for m in ("codex-b","codex-a")]
        kpi_models=[{"chain":"gateway","model":"zeta"},{"chain":"gateway","model":"alpha"},
                    {"chain":"codex","model":"codex-b"}]
        a=t.build_color_registry(rows,kpi_models)
        b=t.build_color_registry(list(reversed(rows)),kpi_models)
        self.assertEqual(a,b)
        self.assertEqual([e["model"] for e in a["color_registry"] if e["chain"]=="gateway"],["zeta","alpha","mid"])
        self.assertEqual([e["model"] for e in a["color_registry"] if e["chain"]=="codex"],["codex-b","codex-a"])
        self.assertEqual(a["color_palette"],t.PALETTE)

    def test_color_registry_wraps_palette_after_ten_models(self):
        rows=[contract_row("gateway",f"m{i:02d}") for i in range(12)]
        reg=t.build_color_registry(rows)["color_registry"]
        self.assertEqual(len(reg),12)
        for i in range(10):self.assertEqual(reg[i]["color"],t.PALETTE[i])
        self.assertEqual(reg[10]["color"],"hsl(110 62% 52%)")
        self.assertEqual(reg[11]["color"],"hsl(157 62% 52%)")
        self.assertEqual(t.colorAt(10),reg[10]["color"])

    def test_same_model_across_model_kind_shares_one_color(self):
        rows=[contract_row("gateway","shared","resolved"),contract_row("gateway","shared","requested")]
        reg=t.build_color_registry(rows)["color_registry"]
        self.assertEqual([(e["chain"],e["model"]) for e in reg],[("gateway","shared")])
        self.assertEqual(t.colorAt(reg[0]["index"]),reg[0]["color"])

    def test_cross_chain_same_model_has_separate_indices(self):
        reg=t.build_color_registry([contract_row("gateway","shared"),contract_row("codex","shared")])["color_registry"]
        self.assertEqual(len(reg),2)
        self.assertNotEqual(reg[0]["index"],reg[1]["index"])
        self.assertNotEqual(reg[0]["color"],reg[1]["color"])

    def test_unverified_rows_stay_null_and_registry_invents_no_zero(self):
        self.request("unverified")
        data=t.load(self.db)
        row=data["rows"][0]
        for key in ("input","output","cache_read","cache_write","total"):self.assertIsNone(row[key])
        self.assertEqual((row["verified"],row["requests"]),(0,1))
        self.assertEqual((data["schema"],data["timezone"]),(1,"Asia/Shanghai"))
        self.assertEqual([e["model"] for e in data["color_registry"]],["auto"])
        self.assertEqual(data["color_palette"],t.PALETTE)

    def test_model_kind_identity_preserved_by_load(self):
        self.request("resolved","gateway","shared","shared")
        self.request("requested","gateway","shared",None)
        data=t.load(self.db)
        self.assertEqual(sorted(r["model_kind"] for r in data["rows"]),["requested","resolved"])
        self.assertEqual([e["model"] for e in data["color_registry"] if e["chain"]=="gateway"],["shared"])

    def test_render_panel_escapes_xss_model_name(self):
        evil="</script><script>alert(1)</script>"
        self.request("xss")
        data=t.load(self.db)
        data["rows"][0]["model"]=evil
        page=t.render_panel(data)
        self.assertIn("\\u003c",page)
        self.assertNotIn(evil,page)
        self.assertIn("token-panel",page)

    def test_legacy_payload_without_registry_still_builds(self):
        self.request("legacy")
        data=t.load(self.db)
        legacy={k:v for k,v in data.items() if k not in ("color_registry","color_palette")}
        self.assertIn("token-panel",t.render_panel(legacy))
        raw=usage_charts.load(self.db)
        raw["token_usage"]=legacy
        payload=usage_charts.build_payload(raw)
        self.assertIn("color_registry",payload["token_usage"])
        self.assertEqual(payload["token_usage"]["color_palette"],t.PALETTE)
        for key in ("cost","credit","requests","models","cache_rate","range","wow"):
            self.assertIn(key,payload["kpi"])

    def test_gw_start_uses_earliest_gateway_day_including_unverified(self):
        early="gw-unverified-early"; late="gw-verified-late"; cx="codex-earlier"
        # 最早网关行：无观测 -> total=null（未验证），仍须决定 gw_start
        self.db.execute("INSERT INTO requests(request_id,created_ts,model,chain,resolved_model) VALUES (?,1760000000,'auto','gateway',NULL)",(early,))
        self.db.execute("INSERT INTO requests(request_id,created_ts,model,chain,resolved_model) VALUES (?,1760086400,'auto','gateway','real')",(late,))
        # 更早的 codex 行不得影响网关接入日
        self.db.execute("INSERT INTO requests(request_id,created_ts,model,chain,resolved_model) VALUES (?,1759913600,'cx','codex',NULL)",(cx,))
        t.save(self.db,[t.gateway_observation(late,1760086400,{"inputTokens":10,"outputTokens":2})])
        data=t.load(self.db)
        expected=self.db.execute("SELECT date(created_ts,'unixepoch','+8 hours') FROM requests WHERE request_id=?",(early,)).fetchone()[0]
        later=self.db.execute("SELECT date(created_ts,'unixepoch','+8 hours') FROM requests WHERE request_id=?",(late,)).fetchone()[0]
        self.assertNotEqual(expected,later)
        self.assertEqual(data["gw_start"],expected)
        early_row=next(r for r in data["rows"] if r["chain"]=="gateway" and r["day"]==expected)
        self.assertIsNone(early_row["total"])
        self.assertEqual(early_row["verified"],0)

    def test_legacy_payload_without_gw_start_still_renders(self):
        self.request("legacy")
        legacy={k:v for k,v in t.load(self.db).items() if k!="gw_start"}
        page=t.render_panel(legacy)
        self.assertIn("token-panel",page)
        raw_script=page.split('id="tk-data">',1)[1].split("</script>",1)[0]
        self.assertNotIn('"gw_start"',raw_script)
        self.assertIn('"rows"',raw_script)

    def test_render_html_removes_daily_cost_model_card_and_dead_js(self):
        self.request("g", "gateway", "auto", "real")
        page = usage_charts.render_html(usage_charts.build_payload(usage_charts.load(self.db)))
        for token in ("每日成本按模型构成", 'id="chModel"', 'id="chModelG"', 'id="pieWrap"',
                      'id="modelSub"', 'id="modelLegend"', 'renderModel()', 'renderPie()'):
            self.assertNotIn(token, page)
        self.assertIn("function renderAll() { renderLegacyToken(); renderCache(); renderErr(); renderLat(); renderMeta(); }", page)
        self.assertNotIn("function renderHour()", page)
        self.assertNotIn("function renderHeat()", page)
        self.assertNotIn("function hourRows(", page)
        for token in ('id="hourTitle"', 'id="hourGTitle"', 'id="heatTitle"', 'id="chHour"', 'id="chHourG"',
                      'id="chHeat"', 'id="chCache"', 'id="chErr"', 'id="chLat"', 'id="meta"', '<h2>运行诊断</h2>'):
            self.assertIn(token, page)

    def test_token_panel_defaults_all_sources_and_lists_codex_without_fake_slice(self):
        self.request("g", "gateway", "auto", "real")
        self.request("c", "codex", "gpt-6-astra")
        data = t.load(self.db)
        page = t.render_panel(data)
        self.assertIn('<option value="all" selected>全部来源</option>', page)
        self.assertIn("chainFilter==='all'||r.chain===chainFilter", page)
        self.assertIn("chainLabel(e.chain)+' · '+labelOf(e.kind)", page)
        self.assertIn('id="tk-source-note"', page)
        self.assertIn("codex 模型当前仅列入未验证清单", page)
        # 饼图口径不变：只画 verified>0 且 total>0 的扇区，全未验证不伪造 0 扇区。
        self.assertIn("e.agg.verified>0&&e.agg.total!=null&&e.agg.total>0", page)
        raw = json.loads(page.split('id="tk-data">', 1)[1].split("</script>", 1)[0])
        self.assertTrue(any(r["chain"] == "codex" and r["model"] == "gpt-6-astra" for r in raw["rows"]))
        self.assertTrue(all(r["total"] is None for r in raw["rows"]))

    # --- R5-01: external_token_usage 合并 ---------------------------------
    def external(self, day, hour, model="gpt-6-sol", requests=47, inp=388184, out=37603,
                 cache_read=2023031, cache_write=0, chain="codex", source="hermes-codex"):
        total = None if inp is None else inp + out + cache_read + cache_write
        self.db.execute("""INSERT OR REPLACE INTO external_token_usage
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (source, day, hour, chain, model, requests, inp, out, cache_read, cache_write, total))

    def codex_request(self, day, hour, rid="cc"):
        self.db.execute("""INSERT INTO requests(request_id,created_ts,model,chain)
            VALUES (?,?,'gpt-6-sol-cc','codex')""", (rid, ts(day, hour)))

    def test_external_rows_merge_into_same_structure_with_hour(self):
        self.external("2026-12-10", 9)
        data = t.load(self.db)
        row = next(r for r in data["rows"] if r["chain"] == "codex")
        self.assertEqual((row["day"], row["hour"], row["model"], row["model_kind"]),
                         ("2026-12-10", 9, "gpt-6-sol", "source_model"))
        self.assertEqual((row["requests"], row["verified"]), (47, 47))
        # 输入归一到“含缓存”口径：input = input_tokens + cache_read + cache_write，
        # 因此 total = input + output 与网关/CC Switch 行一致；cache_read 仍单列。
        self.assertEqual((row["input"], row["output"], row["cache_read"], row["cache_write"], row["total"]),
                         (388184 + 2023031, 37603, 2023031, 0, 2448818))
        self.assertEqual(row["total"], row["input"] + row["output"])
        self.assertEqual((row["cache_read_known"], row["cache_write_known"]), (47, 47))
        # 旧字段与旧顶层键保持兼容
        for key in ("schema", "timezone", "policy", "rows", "gw_start", "color_registry", "color_palette"):
            self.assertIn(key, data)
        self.assertIn({"chain": "codex", "model": "gpt-6-sol"},
                      [{"chain": e["chain"], "model": e["model"]} for e in data["color_registry"]])
        self.assertEqual(t.summarize(data)["codex"]["total"], 2448818)

    def test_every_row_carries_an_hour_between_0_and_23(self):
        self.request("g", "gateway", "auto", "real")
        self.external("2026-12-10", 9)
        for row in t.load(self.db)["rows"]:
            self.assertIn("hour", row)
            self.assertIsInstance(row["hour"], int)
            self.assertTrue(0 <= row["hour"] <= 23, row)

    def test_external_rows_do_not_duplicate_cc_switch_days(self):
        self.codex_request("2026-11-28", 13, "old")
        for day in ("2026-11-28", "2026-11-29", "2026-12-10"):
            self.external(day, 9)
        data = t.load(self.db)
        days = sorted({r["day"] for r in data["rows"] if r["model"] == "gpt-6-sol"})
        self.assertEqual(days, ["2026-11-29", "2026-12-10"])  # 11-28 已有 CC Switch 记录
        cc = [r for r in data["rows"] if r["model"] == "gpt-6-sol-cc"]
        self.assertEqual([(r["day"], r["model_kind"]) for r in cc], [("2026-11-28", "source_model")])

    def test_external_table_missing_or_empty_keeps_old_behaviour(self):
        self.request("g", "gateway", "auto", "real")
        self.db.execute("DROP TABLE external_token_usage")
        data = t.load(self.db)
        self.assertEqual(len(data["rows"]), 1)
        self.assertEqual(data["rows"][0]["model_kind"], "resolved")
        etl.init_ledger(self.db)  # 表不存在时 load 不报错；重建后为空也不改变旧行
        self.assertEqual(len(t.load(self.db)["rows"]), 1)

    def test_external_rows_render_in_token_panel_payload(self):
        self.external("2026-12-10", 9)
        payload = usage_charts.build_payload(usage_charts.load(self.db))
        raw = json.loads(t.render_panel(payload["token_usage"]).split('id="tk-data">', 1)[1].split("</script>", 1)[0])
        self.assertTrue(any(r["model"] == "gpt-6-sol" and r["hour"] == 9 and r["total"] == 2448818
                            for r in raw["rows"]))
        self.assertIn("gpt-6-sol", usage_charts.render_html(payload))

    # --- R5-02: Token 图全联动 + 时段/热力图改口径 ---------------------------
    def _r5_page(self):
        self.request("g", "gateway", "auto", "real")
        self.external("2026-12-10", 9)
        return usage_charts.render_html(usage_charts.build_payload(usage_charts.load(self.db)))

    @staticmethod
    def _r5_cards(page):
        start = page.index('<div class="card"><h3 id="hourTitle">')
        end = page.index('<div class="card"><h3>旧口径缓存指标')
        return page[start:end]

    def test_token_linkage_api_and_single_state_are_exposed(self):
        page = self._r5_page()
        for token in (
            'window.TK={rowsFor,sel,select,clear:clearSel,colorOf:tokenColorOf,labelOf,modelKey:keyOf,renderLegacy}',
            'const sel={model:null,day:null,hour:null}',
            'function rowsFor(o)', 'if(sel.model&&!o.skipModel', 'if(sel.day&&!o.skipDay',
            'if(sel.hour!=null&&!o.skipHour',
            'rowsFor({skipModel:true})', 'rowsFor({skipHour:true})',
            'rowsFor({skipDay:true,skipHour:true})', 'rowsFor({})',
            'window.TK.renderLegacy',
        ):
            self.assertIn(token, page)

    def test_hour_and_heat_cards_have_no_cost_or_credit_units(self):
        cards = self._r5_cards(self._r5_page())
        for token in ("$", "USD", "credits", "点数", "美元", "点"):
            self.assertNotIn(token, cards)
        self.assertIn("每小时请求次数（按模型堆叠）", cards)
        self.assertIn("每小时已验证 Token（按模型堆叠）", cards)
        self.assertIn("星期 × 小时 日均 Token 热力图", cards)
        self.assertIn("右侧 = 该星期日均 Token", cards)
        for token in ('id="chHour"', 'id="chHourG"', 'id="chHeat"'):
            self.assertIn(token, cards)

    def test_hour_and_heat_charts_are_drawn_by_token_panel(self):
        page = self._r5_page()
        for token in (
            "function drawHourBands(hostId,mode)",
            "drawHourBands('chHour','req')", "drawHourBands('chHourG','token')",
            "function drawHeat()", "const unit=isReq?'请求次数':'已验证 Token'",
            "toggleHour(h)", "class:'tk-hour-sel'", "class:'tk-heat-col-sel'",
            "class:'tk-heat-row-sel'", '统计期间该星期出现', 'top 模型 ',
        ):
            self.assertIn(token, page)

    def test_pie_stack_legend_click_through_and_highlights(self):
        page = self._r5_page()
        for token in (
            "toggleModel(s.key)", "toggleModel(k)", "clickSegment(d.day,e.key)",
            "toggleDay(d.day)", "function select(patch)", "function clearSel()",
            'id="tk-chips"', "清除穿透", "class:'tk-stack-day-sel'",
            "class:'tk-slice'+(active?' tk-slice-sel':'')",
            "sel.model===s.key", "未验证请求不补 0",
            # 饼图 = 全部模型（不再 Top 8 + 其他），点颜色联动每日柱，点饼心回总览
            "const slices=entries.map(", 'id="tk-stack-scope"',
            "tk-pie-reset", "返回总览：清除全部穿透", "点击穿透：每日柱状图只看该模型",
            "饼图共 '+entries.length+' 个模型",
        ):
            self.assertIn(token, page)


if __name__=="__main__":unittest.main()


