# 5 分钟预测链路：基线测试准备与数据可审计性审查

日期：2026-10-22  
审查副本：E:\lumo-trade-lab-20261022  
审查范围：五分钟盘中预测、快照、标签成熟与复盘测试  
状态：静态审查完成；基线测试未运行；未修改项目源码

## 结论

当前实现具备因果特征截断、预测新鲜度/交易时段校验、固定目标 K 线和分项指标分母等基本保护；但数据来源与可得时间没有形成可追溯证据，标签也没有完整区分“尚未成熟”“源数据尚未完整”和“成熟后仍缺失”。因此现有复盘分数可用于诊断，不足以单独证明策略具备可交易的预测优势。

本轮未测试准确率、未调参、未触碰生产目录或数据库。隔离副本基线清单中本次指定源码、测试及其直接依赖的哈希均匹配。组领导另已核对整份清单为 495 项、0 项不匹配。

## 代码审查发现

### 已有的保护

- analysis/intraday_calibrated_model.py 的特征由锚点及之前的 K 线构造，并检查时间戳连续性。
- 推理限制沪深主板、当日锚点及较短数据新鲜度；对过期或无法确认的情况会拒绝或降级输出。
- 预测输出将方向、价格点和区间分别设门槛，不把某个单一门槛通过当成完整有效。
- webui/services/intraday_forecast_journal.py 按预测期限分别统计方向命中、点预测误差、概率分数和区间覆盖；方向分母只含已评分结果，未成熟预测不会被算作命中或失败。
- 预测服务声明 entry_actionable=False，当前预测不等同于可执行交易指令。

### 仍影响结论可信度的缺口

1. 数据来源和“当时可见性”无法证明。快照/样本记录没有供应商、源端时间语义、数据接收时间、源 K 线哈希或缓存状态。as_of/created_at 只能近似记录本地生成时间，不能证明该 K 线当时已由源端发布。
2. 期限标签状态过于粗略。样本按可找到的目标 K 线写标签，没有逐期限的 pending、matured、matured_missing、invalid 状态。单个 labeled_at 也不能表示不同期限各自何时成熟。
3. 缺失目标 K 线可能被误判。到了目标时间后若目标 K 线缺失，复盘记作 actual_bar_missing；当前没有数据完整性水位证明该时间段已完整。因此它可能是供应商延迟/采集缺口，而非真正的成熟缺失。
4. 时钟字段不足以审计可行动性。forecast_at、alert_at、order_eligible_at、订单/成交及成本没有贯通。风险事件观察时间和用户实际可以采取行动的时间必须分开。
5. 模型版本身份不够牢固。目前主要记录模型版本字符串，未为预测快照固定模型产物 SHA256；同名产物变化时无法仅凭版本名确认预测所用文件。
6. 预测概率含义需避免混用。当前模型的 down/neutral/up 概率是固定期限终点收益的三分类概率，不等同于期限内曾触及止损的路径风险概率；也不等同于 R4 事件风险影子指标。

## 基线与版本指纹

本次关键文件的 lab 哈希与 LAB_BASELINE_SHA256.csv 中的 lab_copy_sha256 匹配。以下为审查版本指纹（完整清单仍以隔离副本 CSV 为准）：

| 文件 | SHA256 |
|---|---|
| webui/services/intraday_prediction_service.py | 6641C2DA1E632B471F6451B1A2EF2E65BB5D7AAAC825056DCB0530199744CA7E |
| webui/services/intraday_forecast_journal.py | 084BA2381C02BCA4329FC45AA65A797342BC1924238487753111B4EDDC494D8D |
| data_store/schema.py | 28280322AC569BC9E4A326407CF1ED2A65A08F7652E57637CBE45B57E73AD42F |
| analysis/intraday_calibrated_model.py | F49487040A254163747034407A102A9650322CA1E2E5E64157316865165BCF5D |
| tests/test_intraday_calibrated_model.py | 5ECA759AF078EC9B7E005CBD013F25F6ED9B840CD2851F46F5ED0E8D5245736F |
| tests/test_intraday_entry_review_validation_gate.py | CC83B80556921A809474A9AC7ABD6E0734E8558C82B00BF69E978B20BAC1F12E |
| tests/test_intraday_regime_transfer.py | 46F22DBA8DE721A6044B7FA8615581480C22CC74906866059AB38487AA4892EF |
| tests/conftest.py | 8EE4209B6B99BB6908BB2A83B18A0783DA043031C4C6463E506F594AC9AEA422 |
| pytest.ini | C809C969EC7E11B9FF37784E9C6FCC0B7C5148D168E18B05AED797E03FBD6EAD |
| scripts/run_intraday_regime_transfer_20261021.py | 549C16450E59AF61ADD57EFC3EEE16ED9F0A972F80DCCC5E954A9D8A6C88E2D9 |
| data_store/connection.py | C0FFDDA802543CAF8369076D12B68C09D66CB2A84A094C7859177CFE8001749B |
| analysis/intraday_entry_review.py | 72EA1877B86AD8B7F7D8F4665436931BA1F282DA6275FFFB797BC4FF0574EEF1 |

## 候选测试与副作用审查

计划只运行以下针对性测试：

- tests/test_intraday_calibrated_model.py：因果特征、固定时段/午休、时间戳退化、门槛、新鲜度、快照与分母、目标 K 缺失不移位等。模型产物写在 pytest 的 tmp_path；数据库测试将 SQLite 路径指向临时文件。
- tests/test_intraday_entry_review_validation_gate.py：合成 K 线上的规则门控测试，不请求线上数据。
- tests/test_intraday_regime_transfer.py：导入纯统计辅助函数；不要直接运行 scripts/run_intraday_regime_transfer_20261021.py，其主流程会读研究历史文件并写入研究输出目录。

tests/conftest.py 有自动 fixture 会清除部分 KRONOS_* 环境变量。目标测试中数据库 fixture 会再将 KRONOS_SQLITE_PATH 指向 pytest 临时 SQLite；其余测试使用合成输入或临时路径。使用新的 pytest 进程、禁用插件自动加载和 cache provider，可降低共享状态风险。以下命令仅是错峰测试方案，本报告没有执行它。

## 错峰基线测试命令（仅供后续执行）

执行前确认 E:\lumo-trade-lab-20261022\lab_tmp\pytest-baseline-20261022 不存在；该临时目录只应位于 lab 内。使用项目原有 venv 的 Python 作为解释器，工作目录和被测源码仍全部指向 lab。

    $lab = 'E:\lumo-trade-lab-20261022'
    Set-Location -LiteralPath $lab
    $env:KRONOS_PROJECT_ROOT = $lab
    $env:KRONOS_USER_DIR = Join-Path $lab 'lab_tmp\user'
    $env:KRONOS_SQLITE_PATH = Join-Path $lab 'lab_tmp\data\lumo_data.sqlite'
    $env:KRONOS_DATA_DIR = Join-Path $lab 'lab_tmp\data'
    $env:KRONOS_CONFIG_DIR = Join-Path $lab 'lab_tmp\config'
    $env:KRONOS_RESULTS_DIR = Join-Path $lab 'lab_tmp\results'
    $env:KRONOS_LOGS_DIR = Join-Path $lab 'lab_tmp\logs'
    $env:KRONOS_MODELS_DIR = Join-Path $lab 'lab_tmp\models'
    $env:TUSHARE_TOKEN = ''
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
    & 'E:\lumo-trade\.venv-intraday\Scripts\python.exe' -B -m pytest -p no:cacheprovider --basetemp "$lab\lab_tmp\pytest-baseline-20261022" -q tests\test_intraday_calibrated_model.py tests\test_intraday_entry_review_validation_gate.py tests\test_intraday_regime_transfer.py

## 最小补丁提案（本轮没有写代码）

基线通过后，优先做可回滚的“记录完整性”补丁，不改模型权重或决策阈值：

1. 增加逐期限标签状态和成熟时间：pending、matured_scored、matured_missing、invalid；区分因数据完整水位未到而继续等待的状态。
2. 只有当源端/采集端完整性水位覆盖目标时间，才允许将缺失目标 K 线记为 matured_missing；否则记为等待并在后续复盘重试。
3. 为快照记录 forecast_at、order_eligible_at、数据源/源端时间语义、received_at、输入 K 线哈希、特征哈希、模型文件 SHA256 和模型版本。
4. 保持现有分项分母；分别报告未成熟、数据不足、成熟缺失、模型弃权及可评分样本，避免将采集失败伪装成预测失败或成功。
5. 迁移采用新增 nullable 字段/JSON 状态，不重写历史预测；若测试失败，回滚仅限新增 schema 与对应服务逻辑。

下一次测试应先形成未修改基线结果；通过后再提交这个窄范围补丁并只跑相同的定向测试。模型预测质量仍需独立的、时间前推且未参与调参的数据检验，不能由本次静态审查或单元测试推断。

## 本轮动作记录

- 生产目录 E:\lumo-trade：未修改；未运行服务。
- 隔离副本源码：未修改。
- 测试、数据库、实时行情和外部数据：本轮均未运行或读取。
- 唯一新增文件为本报告。
- 当前下一步：等待错峰基线测试安排；测试通过后再评估补丁。
