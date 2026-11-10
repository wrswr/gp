"""Machine-readable implementation and release-boundary status for W0-W7.

This describes engineering state only. It intentionally does not convert
pending data rights, unknown source coverage, or missing mature outcomes into
an availability or model-quality claim.
"""
from __future__ import annotations

from datetime import datetime, timezone


CONTRACT_VERSION = "lumo-w0-w7-implementation-contract-v1"


def implementation_status() -> dict:
    from data_store.source_access_settings import load_access_settings
    access = load_access_settings()
    owner_confirmed = access.get("mode") == "owner_confirmed"
    return {
        "contract_version": CONTRACT_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scope": "engineering_capability_only",
        "release_ready": False,
        "verification": "main_directory_targeted_and_offline_browser_regression_passed_external_gates_pending",
        "dev_feature_iteration": {
            "branch": "dev",
            "state": "main_directory_integrated_research_only",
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
                "provider_rights_and_live_data",
                "mature_direction_labels_or_accuracy_gain",
                "h05_confirmatory_effect_or_formal_score_integration",
                "knowledge_graph_runtime_data_migration_of_legacy_records",
            ],
            "reason": "本轮代码已进入 dev 主目录；真实供应商、成熟标签和统一回测仍按门槛保持 pending/unknown。",
        },
        "work_packages": [
            {"id": "W0", "engineering": "implemented", "operational": "configured_provider_unverified" if owner_confirmed else "blocked_or_documented",
             "state": "owner_confirmed_read_access" if owner_confirmed else "documented_registry_required",
             "confirmed_sources": access.get("confirmed_sources", []),
             "reason": ("所选来源及用途按项目负责人确认开放：" + "、".join(access.get("purposes", [])) + "。这不代表供应商合同、账号或连接已核验；模型训练、原始数据转发、对外分享及前向验证仍按书面登记校验；来源合同与数据时间血缘独立检查。") if owner_confirmed else "数据源访问配置使用书面登记模式或尚未配置；准确阻断原因由每次来源准入检查返回。导入 sidecar 只提供血缘，不授予权利。"},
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
