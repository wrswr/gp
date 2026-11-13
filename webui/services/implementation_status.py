"""Machine-readable implementation and release-boundary status for W0-W7.

This describes engineering state only. It intentionally does not convert
pending data rights, unknown source coverage, or missing mature outcomes into
an availability or model-quality claim.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os


CONTRACT_VERSION = "lumo-w0-w7-implementation-contract-v1"


def _runtime_mode() -> str:
    """Return the explicit runtime mode without weakening release gates.

    ``online_advisory`` is the default: the knowledge-graph route may consume
    the current runtime data while every unverifiable factor remains marked
    unknown/not-confirmed and cannot silently alter the formal scorer.
    """
    value = str(os.environ.get("LUMO_RESEARCH_RUNTIME_MODE", "online_advisory")).strip().lower()
    return value if value in {"online_advisory", "research_legacy"} else "online_advisory"


def implementation_status() -> dict:
    from data_store.source_access_settings import load_access_settings
    access = load_access_settings()
    owner_confirmed = access.get("mode") == "owner_confirmed"
    runtime_mode = _runtime_mode()
    return {
        "contract_version": CONTRACT_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scope": "engineering_capability_only",
        "runtime_mode": runtime_mode,
        "runtime_mode_semantics": "main_route_uses_runtime_data_unknown_safe" if runtime_mode == "online_advisory" else "legacy_research_boundary",
        "release_ready": False,
        "release_ready_scope": "production_deployment_only",
        "verification": "main_directory_targeted_and_offline_browser_regression_passed_external_gates_pending",
        "development_data_policy": {
            "status": "usable_when_present",
            "basis": "project_owner_development_policy",
            "meaning": "本地取得的真实数据可用于开发环境研判与研究；开发阶段不以购买证券接口作为前提。",
            "pit_is_authorization": False,
            "historical_replay": "PIT 描述历史锚点当时能否取得数据；未核验只限制历史回放结论，不阻断当前开发使用。",
        },
        "dev_feature_iteration": {
            "branch": "dev",
            "state": "main_directory_online_advisory",
            "verification": "main_directory_knowledge_graph_and_review_regression_passed_external_gates_pending",
            "verification_evidence": {
                "knowledge_graph_regression": {
                    "test_file_count": 29,
                    "passed": 432,
                    "failed": 0,
                    "skipped": 0,
                    "scope": "local_synthetic_and_temporary_storage",
                },
                "review_daily_forecast_c6_regression": {
                    "test_file_count": 18,
                    "passed": 313,
                    "failed": 0,
                    "subtests_passed": 27,
                    "scope": "local_synthetic_and_temporary_storage",
                },
                "offline_browser_regression": {
                    "scripts": 2,
                    "c6_scenarios": 14,
                    "robyn_routes": 15,
                    "external_socket_attempts": 0,
                    "scope": "local_synthetic_inputs_and_local_chrome",
                },
            },
            "implemented": [
                "factor_inventory_read_only",
                "first_screen_contract_v2_auto_historical_realtime",
                "local_history_and_calendar_observation",
                "daily_direction_diagnostics",
                "daily_direction_complete_slot_audit",
                "daily_horizon_window_diagnostics",
                "single_daily_forecast_preview_path",
                "intraday_direction_diagnostics",
                "factor_relationship_descriptive_diagnostics",
                "evidence_section_status_adapter",
                "industry_breadth_shadow_probe",
                "knowledge_graph_runtime_data_boundary",
                "idempotent_scoped_data_ensure_jobs",
                "leased_worker_fence_and_heartbeat",
            ],
            "not_claimed": [
                "production_environment_http_browser_regression",
                "multi_process_crash_recovery",
                "commercial_provider_contract_or_production_data_rights",
                "historical_point_in_time_lineage_completeness",
                "mature_direction_labels_or_accuracy_gain",
                "h05_confirmatory_effect_or_formal_score_integration",
                "knowledge_graph_runtime_data_migration_of_legacy_records",
            ],
            "reason": "本地已有的真实数据可按项目约定用于 dev 研判；PIT 仅表示历史时点可回放性，不是授权状态。历史发布时间/首次获取时间、成熟标签和统一效果回测未核验时，只限制相应历史结论，不把数据标成不可用于开发。",
        },
        "work_packages": [
            {"id": "W0", "engineering": "implemented", "operational": "configured_provider_unverified" if owner_confirmed else "blocked_or_documented",
             "state": "owner_confirmed_read_access" if owner_confirmed else "documented_registry_required",
             "confirmed_sources": access.get("confirmed_sources", []),
             "reason": ("所选来源和用途按项目负责人确认用于本地开发：" + "、".join(access.get("purposes", [])) + "。开发研判可使用已取得的数据；历史 PIT 是否完整另行记录，不代表授权问题。模型训练、原始数据转发、对外分享及商业生产用途仍按各自范围处理。") if owner_confirmed else "当前数据可用于本地开发研判；来源配置仅影响自动采集入口，不把已经取得的数据标成未验收。历史 PIT 与发布时间/采集时间单独记录。"},
            {"id": "W1", "engineering": "partial", "operational": "blocked",
             "state": "minute_timeline_and_composite_provenance_unknown", "reason": "日线补齐、观察水位持久化和本地有授权导入路径已接入；分钟线缺股票级可信水位/授权区间 API。OHLCV 日线及 efinance 行情/资金流过程缓存与传输边界按调用用途重新检查 W0，未准入时不读缓存或发请求。旧资金流表和旧复合情绪/资讯数据缺少逐行来源、合同版本、发布时间、接收时间及内容哈希，均不能用于当前研判并保持 unknown；包括异步新闻、独立行业接口、热点资讯、量化雷达、星轨、股指期货、多平台新闻、论坛挖掘、通用热榜、专业个股分析、机会发现和事件名称查询入口在内，HTTP/curl/浏览器/缓存边界均加入 W0 fail-closed 门。"},
            {"id": "W2", "engineering": "implemented_with_prior_offline_evidence", "operational": "unverified",
             "state": "live_source_and_five_day_run_unverified", "reason": "离线容量/恢复工程不等于已授权真实源的 200 股、连续 5 交易日验收。"},
            {"id": "W3", "engineering": "implemented", "operational": "shadow_only",
             "state": "per_horizon_journal", "reason": "逐期限输入引用和成熟状态已落账；本次没有成熟样本质量结论。"},
            {"id": "W4", "engineering": "implemented_non_evaluable_when_provenance_missing", "operational": "research_only",
             "state": "decision_snapshot_and_roster", "reason": "当前候选池不是全市场 PIT；缺输入引用/成熟结果时必须保持 non_evaluable。"},
            {"id": "W5", "engineering": "implemented", "operational": "advisory_only",
             "state": "fact_id_selection", "reason": "模型只返回快照事实 ID，程序本地渲染；不改变分数、资格或交易动作。"},
            {"id": "W6", "engineering": "implemented_paper_ledger", "operational": "research_only",
             "state": "local_observation_exit_hold_comparator_api", "reason": "FIFO成本写入、挂单冻结/释放、事务内库存复核及成本迁移的10项离线检查已通过；只读行情对照仍须W0放行、来源合同和完整水位。真实库存、实际订单/fill与完整成本链未接入，不代表退出策略有效。"},
            {"id": "W7", "engineering": "implemented_in_dev_research_surface", "operational": "research_only",
             "state": "main_directory_shadow_candidate", "reason": "研究接口和诊断已进入 dev 主目录，但不替换正式评分/推荐；统一测试、迁移演练、正式构建和发布仍未执行。"},
        ],
        "hard_gates": [
            "source_rights_approved_per_source_frequency_purpose",
            "trusted_intraday_timeline_and_exact_range_provider",
            "mature_frozen_prediction_labels_before_quality_metrics",
            "point_in_time_input_provenance_before_multiday_confirmation",
            "blocked_or_unverified_scoring_dimensions_excluded_from_consensus",
            "source_contract_publish_receive_time_and_payload_hash_per_scored_row",
            "real_lot_fill_and_cost_chain_before_exit_utility_claim",
            "unified_acceptance_suite_and_release_rollback_review",
        ],
    }
