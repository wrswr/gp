from datetime import datetime, timezone
import unittest
from zoneinfo import ZoneInfo
from unittest.mock import patch

from webui.services.daily_forecast_preview_service import build_preview


def _payload(count=25, *, period="daily"):
    rows = []
    for index in range(count):
        close = 10.0 + index * 0.1
        rows.append({
            "date": f"2026-10-{index + 1:02d}",
            "open": close,
            "high": close * 1.02,
            "low": close * 0.98,
            "close": close,
        })
    return {"period": period, "source": "fixture-source", "data_received_at": "2026-11-03T08:00:00Z",
            "price_adjustment": "qfq", "records": rows}


class DailyForecastPreviewServiceTests(unittest.TestCase):
    def test_missing_model_request_uses_zero_return_point_baseline(self):
        now = datetime(2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
        for model in (None, ""):
            with self.subTest(model=model):
                result = build_preview("600000.SH", _payload(), model=model, now=now)
                self.assertEqual(
                    result["forecast"]["model_ref"]["model_id"],
                    "zero-return-b0-v1",
                )
                self.assertEqual(
                    result["candidate_diagnostics"]["baseline_model_id"],
                    "zero-return-b0-v1",
                )
                self.assertEqual(result["forecast"]["horizon_results"][0]["point_return"], 0.0)
                self.assertIsNone(result["forecast"]["horizon_results"][0]["interval"])

    def test_preview_is_unconfirmed_display_only_and_excludes_current_bar(self):
        payload = _payload()
        payload["records"].append({
            "date": "2026-11-03", "open": 20, "high": 21, "low": 19, "close": 20,
        })
        result = build_preview(
            "600000.SH", payload, model="B1",
            now=datetime(2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        self.assertEqual(result["status"], "not_confirmed")
        self.assertFalse(result["persisted"])
        self.assertEqual(result["excluded_current_or_future_bar_count"], 1)
        self.assertEqual(result["forecast"]["anchor"]["date"], "2026-10-25")
        self.assertEqual(result["forecast"]["target_contract"]["target_dates"], [None, None, None])
        self.assertIn("price_adjustment_basis_caller_supplied_unverified", result["evidence_reasons"])
        self.assertEqual(result["compatibility_status"], "not_confirmed")
        self.assertTrue(result["target_contract_compatibility"]["structurally_compatible"],
                        result["target_contract_compatibility"])
        self.assertEqual(result["target_contract_compatibility"]["evidence_status"], "not_confirmed")
        self.assertFalse(result["input_evidence"]["analysis_allowed"])
        self.assertEqual(result["input_evidence"]["price_adjustment"], "qfq")
        self.assertIn("caller_code_suffix_unverified", result["evidence_reasons"])

    def test_preview_rejects_intraday_data(self):
        with self.assertRaisesRegex(ValueError, "requires_daily_bars"):
            build_preview("600000.SH", _payload(period="5m"))

    def test_preview_rejects_unknown_price_adjustment_instead_of_guessing(self):
        payload = _payload()
        payload.pop("price_adjustment")
        with self.assertRaisesRegex(ValueError, "price_adjustment_unknown"):
            build_preview("600000.SH", payload)

    def test_bare_stock_code_has_only_unverified_display_exchange(self):
        result = build_preview(
            "600000", _payload(),
            now=datetime(2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        self.assertEqual(result["forecast"]["exchange"], "SSE")
        self.assertIn("exchange_inferred_from_code_prefix_unverified", result["evidence_reasons"])
        self.assertEqual(result["status"], "not_confirmed")

    def test_preview_rejects_insufficient_history(self):
        with self.assertRaisesRegex(ValueError, "requires_21_completed_closes"):
            build_preview("600000.SH", _payload(count=20))

    def test_preview_rejects_invalid_ohlc(self):
        payload = _payload()
        payload["records"][0]["high"] = 1
        with self.assertRaisesRegex(ValueError, "daily_bar_ohlc_inconsistent"):
            build_preview("600000.SH", payload)

    def test_preview_rejects_oversized_input(self):
        with self.assertRaisesRegex(ValueError, "daily_records_limit_exceeded"):
            build_preview("600000.SH", _payload(count=501))

    def test_kronos_runs_as_local_unarchived_research_preview(self):
        sessions = [(f"202611{day:02d}", 1) for day in (4, 5, 6)]
        model_ref = {"model_id": "NeoQuasar/Kronos-mini", "weights_sha256": "a" * 64,
                     "tokenizer_sha256": "b" * 64, "artifact_source": "local_hash_pinned"}
        calls = []
        with patch("data_store.official_calendar.calendar_rows", return_value=(sessions, {})):
            result = build_preview(
                "600000.SH", _payload(), model="KRONOS", now=datetime(
                    2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
                kronos_model_ref=model_ref,
                kronos_runner=lambda rows, dates: (calls.append((rows, dates)) or
                    ([{"close": 10.5}, {"close": 10.4}, {"close": 10.8}], model_ref)),
            )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], ["2026-11-04", "2026-11-05", "2026-11-06"])
        self.assertFalse(result["persisted"])
        self.assertEqual(result["status"], "not_confirmed")
        self.assertTrue(result["forecast"]["research_only"])
        self.assertTrue(result["forecast"]["model_ref"]["research_only"])
        self.assertEqual(result["forecast"]["model_ref"]["prediction_method"],
                         "kronos_daily_preview_unconfirmed")
        self.assertEqual(result["forecast"]["horizon_results"][0]["point_price"], 10.5)

    def test_kronos_never_silently_falls_back_when_runner_is_unavailable(self):
        with self.assertRaisesRegex(ValueError, "local_kronos_research_runner_not_configured"):
            build_preview("600000.SH", _payload(), model="KRONOS")

    def test_kronos_requires_reviewed_target_calendar_and_valid_output(self):
        model_ref = {"model_id": "NeoQuasar/Kronos-mini", "weights_sha256": "a" * 64,
                     "tokenizer_sha256": "b" * 64}
        with patch("data_store.official_calendar.calendar_rows", return_value=([], {})):
            with self.assertRaisesRegex(ValueError, "local_kronos_research_target_calendar_unavailable"):
                build_preview("600000.SH", _payload(), model="KRONOS",
                              kronos_model_ref=model_ref, kronos_runner=lambda *_args: ([], model_ref))
        with patch("data_store.official_calendar.calendar_rows", return_value=(
                [("20261104", 1), ("20261105", 1), ("20261106", 1)], {})):
            with self.assertRaisesRegex(ValueError, "local_kronos_research_output_incomplete"):
                build_preview("600000.SH", _payload(), model="KRONOS",
                              kronos_model_ref=model_ref, kronos_runner=lambda *_args: ([], model_ref))

    def test_preview_identity_changes_when_cache_or_freshness_evidence_changes(self):
        payload = _payload()
        payload.update({"cache_status": "fresh", "cache_source": "sina",
                        "data_stale": False, "provenance_status": "observed"})
        fresh = build_preview(
            "600000.SH", payload,
            now=datetime(2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        stale_payload = dict(payload, cache_status="stale_fallback", data_stale=True)
        stale = build_preview(
            "600000.SH", stale_payload,
            now=datetime(2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        self.assertNotEqual(fresh["input_evidence"]["input_sha256"],
                            stale["input_evidence"]["input_sha256"])
        self.assertIn("input_data_stale", stale["evidence_reasons"])
        self.assertEqual(stale["input_evidence"]["price_adjustment"], "qfq")

    def test_quote_receipt_metadata_cannot_replace_daily_bar_receipt_or_change_input_hash(self):
        payload = _payload()
        payload.pop("data_received_at")
        baseline = build_preview(
            "600000.SH", payload,
            now=datetime(2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        with_quote = dict(payload, quote_updated_at="2026-11-03T09:30:00+00:00",
                          quote={"price": 99.99, "received_at": "2026-11-03T09:30:00+00:00"})
        quote_preview = build_preview(
            "600000.SH", with_quote,
            now=datetime(2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        self.assertIsNone(quote_preview["input_evidence"]["received_at"])
        self.assertEqual(baseline["input_evidence"]["input_sha256"],
                         quote_preview["input_evidence"]["input_sha256"])

    def test_realtime_quote_overlay_in_current_daily_bar_is_excluded_from_forecast_input(self):
        payload = _payload()
        baseline = build_preview(
            "600000.SH", payload,
            now=datetime(2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        # KlineService may overlay a live quote into today's displayed daily
        # bar. The preview must exclude that whole provisional bar, not just
        # ignore the quote's separate receipt timestamp.
        payload["records"].append({
            "date": "2026-11-03", "open": 20, "high": 99.99,
            "low": 19, "close": 99.99, "pct_chg": 399.95,
        })
        payload["quote"] = {
            "price": 99.99, "received_at": "2026-11-03T02:00:00+00:00",
            "post_close_verified": False, "forecast_input_allowed": False,
        }
        payload["quote_updated_at"] = "2026-11-03T02:00:00+00:00"
        with_overlay = build_preview(
            "600000.SH", payload,
            now=datetime(2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        self.assertEqual(with_overlay["excluded_current_or_future_bar_count"], 1)
        self.assertEqual(with_overlay["forecast"]["anchor"], baseline["forecast"]["anchor"])
        self.assertEqual(with_overlay["input_evidence"]["input_sha256"],
                         baseline["input_evidence"]["input_sha256"])


    def test_previous_session_overlay_uses_original_provider_bar(self):
        payload = _payload()
        now = datetime(2026, 11, 3, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
        baseline = build_preview("600000.SH", payload, now=now)
        payload["provider_last_bar"] = dict(payload["records"][-1])
        payload["records"][-1].update(close=99.99, high=99.99)
        preview = build_preview("600000.SH", payload, now=now)
        self.assertEqual(preview["forecast"]["anchor"], baseline["forecast"]["anchor"])
        self.assertEqual(preview["input_evidence"]["input_sha256"],
                         baseline["input_evidence"]["input_sha256"])

    def test_after_close_overlay_uses_original_current_session_provider_bar(self):
        now = datetime(2026, 11, 3, 16, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
        raw_bar = {"date": "2026-11-03", "open": 20, "high": 21, "low": 19, "close": 20}
        baseline_payload = _payload()
        baseline_payload.update({"source": "sina", "cache_status": "fresh",
                                 "cache_source": "sina", "data_stale": False})
        baseline_payload["records"].append(dict(raw_bar))
        baseline_payload["provider_last_bar"] = dict(raw_bar)
        baseline = build_preview("600000.SH", baseline_payload, now=now)

        overlaid_payload = dict(baseline_payload)
        overlaid_payload["records"] = [dict(row) for row in baseline_payload["records"]]
        overlaid_payload["records"][-1].update(close=99.99, high=99.99)
        overlaid_payload["quote"] = {"price": 99.99, "applied": True,
                                      "post_close_verified": False,
                                      "forecast_input_allowed": False}
        overlaid_payload["quote_updated_at"] = "2026-11-03T08:01:00Z"
        preview = build_preview("600000.SH", overlaid_payload, now=now)

        self.assertEqual(preview["forecast"]["anchor"], baseline["forecast"]["anchor"])
        self.assertEqual(preview["input_evidence"]["input_sha256"],
                         baseline["input_evidence"]["input_sha256"])


if __name__ == "__main__":
    unittest.main()
