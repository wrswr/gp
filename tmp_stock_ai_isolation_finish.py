# coding: utf-8
from pathlib import Path
import re
root=Path(r"E:\lumo-trade")

p=root/"webui/robyn_app.py"; s=p.read_text(encoding="utf-8")
bad='    except StockResearchAIBlocked as exc:\n        return _json_response({"success": False, "status": "disabled", "error": str(exc), "reason": exc.reason_code}, status_code=410)\n'
# The first catch was accidentally added to an unrelated mine-sweeper route; remove only that occurrence.
start=s.index('@_native_post("/api/mine-sweeper/blacklist/add")')
end=s.index('@_native_post("/api/mine-sweeper/blacklist/remove")',start)
chunk=s[start:end]
if bad not in chunk: raise SystemExit("unexpected non-AI catch state")
s=s[:start]+chunk.replace(bad,"",1)+s[end:]
# Add the missing catch to the refresh endpoint only.
start=s.index('def post_ai_watchlist_digest_refresh_api')
end=s.index('@_native_get("/api/intraday-review',start)
chunk=s[start:end]
if 'except StockResearchAIBlocked' not in chunk:
 marker='    except ValueError as exc:\n'
 if marker not in chunk: raise SystemExit("refresh endpoint catch marker missing")
 chunk=chunk.replace(marker,bad+marker,1)
s=s[:start]+chunk+s[end:]
p.write_text(s,encoding="utf-8",newline=""); print("patched robyn route catches")

p=root/"webui/templates/stock_analysis_home.html"; s=p.read_text(encoding="utf-8")
s=s.replace("            const aiEventCode = String(scenarioStock?.code || '').trim();\n","")
s=re.sub(r'data-ai-bullish-events="[^"]*"','data-local-bullish-events',s)
s=re.sub(r'data-ai-bearish-events="[^"]*"','data-local-bearish-events',s)
s=s.replace("DeepSeek 正在识别近90天利好催化…","本次快照无可计入的已核验利好事件。")
s=s.replace("DeepSeek 正在识别近90天隐蔽风险…","本次快照无可计入的已核验利空或风险事件。")
a=s.find("            // Hydrate semantic news events via DeepSeek-V3")
if a<0: raise SystemExit("news auto-fill block not found")
b=s.find("\n            }\n        }\n\n        function clamp(value, min, max) {",a)
if b<0: raise SystemExit("news auto-fill block terminator not found")
# Drop the if body and keep the containing renderer's closing brace.
s=s[:a]+"            // No external sentiment request or historical AI cache read is made here."+s[b+len("\n            }"):]
a=s.find("        const aiBriefCodeInput = document.getElementById('aiBriefCodeInput');")
b=s.find("        loadSummary();",a)
if a<0 or b<0: raise SystemExit("AI controls block not found")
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
if "fetch('/api/ai-brief/" in s or "fetch(url, { method: forceFlag" in s: raise SystemExit("AI fetch remains in stock page")
p.write_text(s,encoding="utf-8",newline=""); print("patched stock research page")

# Disable stale model selector option on the stock review page only.
s=s.replace('''<option value="KRONOS">Kronos（服务端就绪后可归档）</option>''','''<option value="KRONOS" disabled>Kronos（不用于个股研判）</option>''')
p.write_text(s,encoding="utf-8",newline="")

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
print("created contract")

