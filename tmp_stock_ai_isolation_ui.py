# coding: utf-8
from pathlib import Path
import re
root=Path(r"E:\lumo-trade")
p=root/"webui/templates/stock_analysis_home.html"; s=p.read_text(encoding="utf-8")
s=s.replace("④ DeepSeek-V3 人话研判简报与隐蔽公告排雷","④ 个股第三方 AI 研判（已停用）")
s=s.replace('title="忽略当日缓存，重新调用 DeepSeek-V3"','title="第三方 AI 判断不进入个股研判"')
s=s.replace('placeholder="输入6位代码，如 000538（或点击体检卡片上的 AI简报）"','placeholder="第三方 AI 个股判断已停用"')
s=s.replace('title="扫描全部自选股，只对异动与强势股生成今日盘后日报"','title="第三方 AI 个股建议已停用"')
s,n=re.subn(r'<button type="button" data-quick-aibrief=.*?AI简报</button>','<span title="第三方 AI 判断不进入个股研判" style="border:1px solid #e2e8f0;background:#f8fafc;color:#64748b;border-radius:6px;padding:1px 6px;font-size:11px;">AI简报已停用</span>',s)
a=s.find("            rbOut.querySelectorAll('button[data-quick-aibrief]')")
if a>=0:
 b=s.find("\n        }\n\n        const blCodeInput",a)
 if b<0: raise SystemExit("quick AI button handler boundary")
 s=s[:a]+s[b:]
s=s.replace("model: window._kronosModelLoaded ? 'KRONOS' : 'B0',","model: 'B0',")
if "fetch('/api/ai-brief/" in s or "data-quick-aibrief" in s or "runAiBrief(code" in s: raise SystemExit("stock page still has an AI action")
p.write_text(s,encoding="utf-8",newline=""); print("patched page labels and quick AI action",n)

p=root/"analysis/ai_brief_service.py"; s=p.read_text(encoding="utf-8")
for fn in ("classify_stock_news_events","generate_watchlist_daily_digest"):
 a=s.index("def "+fn+"("); b=s.index("_blocked_stock_research_ai()\n",a)
 call_start=b-4
 call=s[call_start:b+len("_blocked_stock_research_ai()\n")]
 s=s[:call_start]+s[b+len("_blocked_stock_research_ai()\n"):]
 doc=s.index('"""',a); doc_end=s.index('"""',doc+3)+3
 s=s[:doc_end]+"\n    "+call.strip()+s[doc_end:]
p.write_text(s,encoding="utf-8",newline=""); print("fixed ai service docstring order")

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
print("created research contract")

