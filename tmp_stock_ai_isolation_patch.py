# coding: utf-8
from pathlib import Path
import re
root=Path(r"E:\lumo-trade")

def edit(rel, fn):
 p=root/rel; s=p.read_text(encoding="utf-8"); t=fn(s)
 if t==s: raise SystemExit("no change: "+rel)
 p.write_text(t,encoding="utf-8",newline=""); print("patched",rel)

def ai(s):
 marker='DEFAULT_LLM_CONFIG_PATH = Path("/data/user/data/llm_config.json")\n'
 if marker not in s: raise SystemExit("ai config marker")
 s=s.replace(marker,marker+'\n\nclass StockResearchAIBlocked(RuntimeError):\n    """Third-party directional judgment is disabled in stock-research paths."""\n    reason_code = "third_party_ai_judgment_disabled"\n\n\ndef _blocked_stock_research_ai() -> None:\n    raise StockResearchAIBlocked("股票研判仅使用 Lumo 自有逻辑；第三方 AI 方向判断及其缓存已停用。")\n',1)
 # Config remains visible, but the status makes the stock-research scope explicit.
 s=s.replace('"label": f"DeepSeek-V3 ({cfg[\'model\']})" if cfg["configured"] else "未配置大模型",\n    }','"label": f"DeepSeek-V3 ({cfg[\'model\']})" if cfg["configured"] else "未配置大模型",\n        "stock_research_decisions_enabled": False,\n        "stock_research_decisions_reason": "third_party_ai_judgment_disabled",\n    }',1)
 # public model methods must stop before config/cache/network access.
 for name in ("generate_stock_ai_brief","classify_stock_news_events"):
  a=s.index("def "+name+"("); body=s.index("\n",s.index(") -> dict[str, Any]:",a))+1
  s=s[:body]+"    _blocked_stock_research_ai()\n"+s[body:]
 a=s.index("def generate_watchlist_daily_digest("); body=s.index("\n",s.index(") -> dict[str, Any]:",a))+1
 s=s[:body]+"    _blocked_stock_research_ai()\n"+s[body:]
 return s
edit("analysis/ai_brief_service.py",ai)

def suite(s):
 def add_after_doc(name, code):
  nonlocal s
  a=s.index("    def "+name+"(")
  d=s.index('"""',a); e=s.index('"""',d+3)+3
  s=s[:e]+"\n"+code+s[e:]
 add_after_doc("trigger_ai_interpretation",'        return {"success": False, "status": "disabled", "reason": "third_party_ai_judgment_disabled", "message": "股票研判只使用 Lumo 自有逻辑。"}')
 add_after_doc("trigger_panel_overlay",'        suite_data = self.get_full_payload(code)\n        panel = suite_data.get("panel") or {}\n        overlay = _unavailable_overlay(str(tier or "lite"), "third_party_ai_judgment_disabled")\n        return {"success": False, "overlay": overlay, "merged_panel": panel}')
 add_after_doc("_collect_analysis_overlay",'        return {"data_status": "unavailable", "last_updated": None, "reviewed": False,\n                "tier": "lite", "great_divide_override": None, "risks": [],\n                "panel_insights": {}, "buy_zones": None, "narrative_override": None,\n                "reason": "third_party_ai_judgment_disabled; historical output retained but excluded"}')
 marker='_OVERLAY_NS = "analysis_overlay"\n'
 if marker not in s: raise SystemExit("overlay namespace")
 s=s.replace(marker,marker+'\n\ndef _unavailable_overlay(tier: str, reason: str) -> dict:\n    return {"data_status": "unavailable", "last_updated": None, "reviewed": False,\n            "tier": tier, "great_divide_override": None, "risks": [],\n            "panel_insights": {}, "buy_zones": None, "narrative_override": None,\n            "reason": reason}\n',1)
 return s
edit("analysis/stock_analysis_suite.py",suite)

def engine(s):
 marker='    """生成 overlay。lite 不调 LLM；medium/deep 调用 + 校验 + 至多 retries 次重试，全失败回退。"""\n'
 if marker not in s: raise SystemExit("engine doc marker")
 return s.replace(marker,marker+'    return _unavailable(tier if tier in TIERS else "medium", "third_party_ai_judgment_disabled", now_iso)\n',1)
edit("analysis/analysis_overlay/engine.py",engine)

def quick(s):
 marker='        if not facts:\n            raise ValueError("本次快照没有可供模型整理的事实或数据")\n'
 if marker not in s: raise SystemExit("quick facts")
 s=s.replace(marker,marker+'        return {"success": True, "status": "ready", "model": "本地事实模板",\n                "result": self._local_fallback(facts, reason="third_party_ai_judgment_disabled")}\n',1)
 marker='    def _run(self, job_id: str, prompt: str, facts: list[dict], model_name: str) -> None:\n'
 if marker not in s: raise SystemExit("quick worker")
 s=s.replace(marker,marker+'        result = self._local_fallback(facts, reason="third_party_ai_judgment_disabled")\n        with self._lock:\n            job = self._jobs.get(job_id)\n            if job:\n                job.update({"status": "ready", "result": result, "error": None,\n                            "model": "本地事实模板", "updated_at": datetime.now()})\n        return\n',1)
 marker='    def get(self, job_id: str) -> dict:\n'
 if marker not in s: raise SystemExit("quick get")
 s=s.replace(marker,marker+'        return {"success": False, "status": "disabled", "error": "third_party_ai_judgment_disabled"}\n',1)
 return s
edit("webui/services/quick_review_llm_service.py",quick)

def svc(s):
 a=s.index("    def trigger_ai_interpretation("); b=s.index("    def _run_related_news_job(",a)
 block='''    def trigger_ai_interpretation(self, code: str, name: str = "", model_full_key: Optional[str] = None, force_refresh: bool = False) -> Dict[str, Any]:
        return {"success": False, "status": "disabled", "reason": "third_party_ai_judgment_disabled"}

    def start_ai_interpretation(self, code: str, name: str = "", model_full_key: Optional[str] = None, force_refresh: bool = False) -> Dict[str, Any]:
        return {"success": False, "status": "disabled", "reason": "third_party_ai_judgment_disabled"}

    def get_ai_interpretation(self, code: str) -> Dict[str, Any]:
        return {"success": False, "status": "disabled", "reason": "third_party_ai_judgment_disabled"}

'''
 return s[:a]+block+s[b:]
edit("webui/services/stock_suite_service.py",svc)

def routes(s):
 imports=[
 ('    from analysis.ai_brief_service import DEFAULT_DB_PATH, generate_stock_ai_brief\n','    from analysis.ai_brief_service import StockResearchAIBlocked, DEFAULT_DB_PATH, generate_stock_ai_brief\n'),
 ('    from analysis.ai_brief_service import DEFAULT_DB_PATH, classify_stock_news_events\n','    from analysis.ai_brief_service import StockResearchAIBlocked, DEFAULT_DB_PATH, classify_stock_news_events\n'),
 ('    from analysis.ai_brief_service import DEFAULT_DB_PATH, generate_watchlist_daily_digest\n','    from analysis.ai_brief_service import StockResearchAIBlocked, DEFAULT_DB_PATH, generate_watchlist_daily_digest\n')]
 for a,b in imports:s=s.replace(a,b)
 catch='    except StockResearchAIBlocked as exc:\n        return _json_response({"success": False, "status": "disabled", "error": str(exc), "reason": exc.reason_code}, status_code=410)\n'
 s=s.replace('    except ValueError as exc:\n        return _json_response({"success": False, "error": str(exc)}, status_code=400)\n',catch+'    except ValueError as exc:\n        return _json_response({"success": False, "error": str(exc)}, status_code=400)\n',4)
 marker='    payload = _request_json(request)\n    scope_error = _stock_universe_rejection_response(payload.get("code"))\n    if scope_error:\n        return scope_error\n    try:\n        requested_model = str(payload.get("model") or "B0").strip().upper()\n'
 repl='    payload = _request_json(request)\n    requested_model = str(payload.get("model") or "B0").strip().upper()\n    if requested_model in {"KRONOS", "KRONOS-MINI"}:\n        return _json_response({"success": False, "status": "not_confirmed", "error": "third_party_pretrained_model_not_allowed_in_stock_review"}, status_code=422)\n    scope_error = _stock_universe_rejection_response(payload.get("code"))\n    if scope_error:\n        return scope_error\n    try:\n'
 if marker not in s: raise SystemExit("preview route marker")
 s=s.replace(marker,repl,1)
 marker='            requested_model = str(payload.get("model") or "B0").upper()\n            kronos_runner = None\n'
 repl='            requested_model = str(payload.get("model") or "B0").upper()\n            if requested_model == "KRONOS":\n                return _json_response({"success": False, "status": "not_confirmed", "reasons": ["third_party_pretrained_model_not_allowed_in_stock_review"]}, status_code=422)\n            kronos_runner = None\n'
 if marker not in s: raise SystemExit("formal kronos route")
 return s.replace(marker,repl,1)
edit("webui/robyn_app.py",routes)

def preview(s):
 marker='    model_id = str(model or "B0").strip().upper()\n'
 if marker not in s: raise SystemExit("preview model marker")
 return s.replace(marker,marker+'    if model_id in {"KRONOS", "KRONOS-MINI"}:\n        raise ValueError("third_party_pretrained_model_not_allowed_in_stock_review")\n',1)
edit("webui/services/daily_forecast_preview_service.py",preview)

def formal(s):
 marker='    if not isinstance(model, str) or model.upper() not in {"B0", "B1", "KRONOS"}:\n        return _blocked("daily_forecast_model_not_enabled_in_p3")\n'
 if marker not in s: raise SystemExit("formal model allowlist")
 return s.replace(marker,'    if not isinstance(model, str) or model.upper() not in {"B0", "B1"}:\n        reason = "third_party_pretrained_model_not_allowed_in_stock_review" if isinstance(model, str) and model.upper() == "KRONOS" else "daily_forecast_model_not_enabled_in_p3"\n        return _blocked(reason)\n',1)
edit("webui/services/daily_forecast_application_service.py",formal)

def opportunity(s):
 a=s.index("        # 步骤3.5: LLM深度分析"); mark="        self._emit('stage_done', stage='llm')\n"; b=s.index(mark,a)+len(mark)
 repl='''        logger.info("\\\\n跳过第三方 AI 个股判断（Lumo 自有规则继续运行）")
        self._emit('stage_start', stage='llm')
        self._emit('stage_skip', stage='llm', detail='third_party_ai_judgment_disabled')
        self._emit('stage_done', stage='llm')
'''
 s=s[:a]+repl+s[b:]
 marker='    def _process_single_llm_task(self, llm_analyzer: LLMAnalyzer, stock_result: Dict) -> bool:\n'
 if marker not in s: raise SystemExit("opportunity private worker")
 return s.replace(marker,marker+'        return False  # blocked before config access or any provider invocation\n',1)
edit("scripts/run_opportunity_discovery.py",opportunity)

def template(s):
 s=s.replace("            const aiEventCode = String(scenarioStock?.code || '').trim();\n","")
 s=re.sub(r'data-ai-bullish-events="[^"]*"','data-local-bullish-events',s)
 s=re.sub(r'data-ai-bearish-events="[^"]*"','data-local-bearish-events',s)
 s=s.replace("DeepSeek 正在识别近90天利好催化…","本次快照无可计入的已核验利好事件。")
 s=s.replace("DeepSeek 正在识别近90天隐蔽风险…","本次快照无可计入的已核验利空或风险事件。")
 a=s.find("            // Hydrate semantic news events via DeepSeek-V3")
 if a>=0:
  b=s.find("\n        }\n        const _origRenderBlacklistTags",a)
  if b<0: raise SystemExit("event-fetch block end")
  s=s[:a]+"            // Historical third-party sentiment caches are not read or rendered.\n"+s[b:]
 a=s.find("        const aiBriefCodeInput = document.getElementById('aiBriefCodeInput');")
 b=s.find("        loadSummary();",a)
 if a<0 or b<0: raise SystemExit("AI controls")
 replacement='''        const aiBriefCodeInput = document.getElementById('aiBriefCodeInput');
        const aiBriefRunBtn = document.getElementById('aiBriefRunBtn');
        const aiBriefRefreshBtn = document.getElementById('aiBriefRefreshBtn');
        const aiBriefStatus = document.getElementById('aiBriefStatus');
        const aiDigestBtn = document.getElementById('aiDigestBtn');
        if (aiBriefStatus) aiBriefStatus.textContent = '个股方向与操作判断只由 Lumo 自有逻辑生成；第三方 AI 研判已停用。';
        [aiBriefCodeInput, aiBriefRunBtn, aiBriefRefreshBtn, aiDigestBtn].forEach((control) => {
            if (control) { control.disabled = true; control.title = '第三方 AI 判断不进入个股研判'; }
        });

'''
 s=s[:a]+replacement+s[b:]
 s=s.replace('        loadAiBriefStatus();\n','')
 if "fetch('/api/ai-brief/" in s: raise SystemExit("template still fetches ai-brief")
 return s
edit("webui/templates/stock_analysis_home.html",template)

doc=root/"docs/data_contract/NO_EXTERNAL_AI_STOCK_JUDGMENT_CONTRACT.md"
doc.parent.mkdir(parents=True,exist_ok=True)
doc.write_text("""# 个股研判第三方 AI 判断隔离契约

生效日期：2026-12-14

## 目的与范围
个股方向、评分、风险、预测、横截面排名、推荐及交易建议必须由 Lumo 自有、可审计的规则或经独立验证的本地研究流程生成。不得向第三方 AI 请求上述判断，也不得消费供应商 AI 字段、网页 AI 解读、第三方预测输出或历史 AI 判断缓存。

## 禁止进入研判的路径
- 个股多空定调、新闻利好/利空分类、自选股日报操作建议。
- 第三方生成的 K 线、方向、目标价、概率、风险、推荐、买卖建议。
- 上述输出的缓存读取、页面自动补位、定时任务、批量脚本、报告旁路、异常回退及训练样本回灌。
- 本地预训练模型或其他供应商 AI 输出作为正式研判或兜底。

## 允许的数据与本地处理
原始证券事实继续按数据权限合同采集，包括行情、成交量额、公告/财报原文、发布时间、来源、资金流及其他可核验字段。允许用确定性本地模板整理事实；模板必须保留来源与核验状态，不能推断方向，证据不足时明确缺失/弃权。

## 配置、客户端和历史记录
本契约不删除或更改通用 LLM 客户端、API 密钥、环境变量、模型/供应商配置，也不全局禁用 AI；非个股研判用途可继续使用通用能力。历史第三方 AI 记录保持原样留档，但不得被当前页面、研判、评分、推荐或训练读取为有效结论。

## 验收要求
- 研判相关直接 API 在检查配置、读缓存、读取旧结论或发起网络请求前 fail-closed。
- 个股页不自动请求新闻 AI，不展示历史缓存定调；按钮明确停用。
- quick-review 只运行本地确定性事实模板。
- 研判服务中的 overlay 不调用供应商，不读取/写入外部判断缓存。
- 预览与正式预测拒绝第三方预训练模型；Lumo 自有基线保持原逻辑。
- 测试覆盖缓存已存在/不存在、配置存在/不存在、多个股票代码、直接 API/后台/批量路径，并断言供应商调用计数为零。
""",encoding="utf-8",newline="")
print("created docs/data_contract/NO_EXTERNAL_AI_STOCK_JUDGMENT_CONTRACT.md")

