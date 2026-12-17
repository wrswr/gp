"""Read-only, offline evidence audit of job 10249af1edac. No production writes."""
from __future__ import annotations

import json
from datetime import datetime
import math
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from unittest.mock import patch


def main():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    connect = sqlite3.connect
    def readonly(path):
        conn = connect(path.resolve().as_uri() + '?mode=ro', uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        return conn

    with readonly(root / 'runtime/data/webui_jobs.sqlite') as jobs, \
         readonly(root / 'runtime/data/lumo_data.sqlite') as market, \
         tempfile.TemporaryDirectory(prefix='lumo-evidence-') as tmp:
        job = jobs.execute('SELECT params_json,result_json,started_at,finished_at FROM webui_jobs WHERE id=?',
                           ('10249af1edac',)).fetchone()
        if not job:
            raise RuntimeError('job_not_found')
        params, result = json.loads(job['params_json']), json.loads(job['result_json'])
        stocks = result['stocks']
        codes = params['stock_codes']
        if len(codes) != 51 or len(set(codes)) != 51 or set(codes) != {s['code'] for s in stocks}:
            raise RuntimeError('roster_mismatch')
        os.environ.update(KRONOS_USER_DIR=tmp, KRONOS_SQLITE_PATH=str(Path(tmp) / 'unused.sqlite'),
                          KRONOS_RESULTS_DIR=str(Path(tmp) / 'results'), LUMO_OFFLINE_MODE='1',
                          KRONOS_DISABLE_TORCH='1')
        attempts = []
        def deny(*args, **kwargs):
            attempts.append('external_or_database_call')
            raise RuntimeError('offline_audit_blocked')
        with patch.object(sqlite3, 'connect', deny), patch.object(socket.socket, 'connect', deny), \
             patch.object(socket, 'getaddrinfo', deny):
            import pandas as pd
            from analysis.opportunity_scorer import OpportunityScorer
            from analysis.review_context import build_review_context
            from analysis.forward_ledger import read_verified_m1_cohort, m1_row_matches_price
            from data_store.daily_forecast_repo import DailyForecastRepository
            from data_store.data_coverage_repo import payload_sha256
            from webui.services.quick_review_llm_service import _make_facts, _validate_output
            from webui.services.stock_review_presentation import review_display_copy
            from analysis.llm_service import LLMAnalyzer
            from analysis import ai_brief_service
            from data_store.local_market_scan import read_local_market_scan_snapshot

            scorer = object.__new__(OpportunityScorer)
            cohort, rank_error = read_verified_m1_cohort(market, '2026-12-14', '2026-12-14T22:40:13.484245+08:00')
            market_scan = read_local_market_scan_snapshot('2026-12-14', '2026-12-14T22:40:13.484245+08:00')
            rows = []
            guards = [patch.object(LLMAnalyzer, '_call_provider_raw', deny),
                      patch.object(ai_brief_service, 'generate_stock_ai_brief', deny),
                      patch.object(ai_brief_service, 'classify_stock_news_events', deny)]
            for guard in guards:
                guard.start()
            for stock in stocks:
                code = stock['code']
                forecast = stock.get('daily_forecast') or {}
                try:
                    DailyForecastRepository._validate_snapshot(forecast, require_model_input_snapshot=True)
                    snapshot_status = 'hash_valid'
                except (ValueError, TypeError, KeyError) as exc:
                    snapshot_status = str(exc)
                records = (forecast.get('model_input_snapshot') or {}).get('records') or []
                provenance = stock.get('market_data_provenance') or {}
                latest = provenance.get('latest_bar_observation') or {}
                batch = market.execute('SELECT * FROM ohlcv_observation_batch WHERE batch_id=? AND code=?',
                                       (latest.get('batch_id'), code)).fetchone()
                batch_status = 'missing_batch'
                window_status = 'unverified'
                if batch:
                    bars = [dict(r) for r in market.execute(
                        'SELECT ts AS timestamps,open,high,low,close,volume,amount FROM ohlcv_observation_bar '
                        'WHERE batch_id=? ORDER BY ts', (batch['batch_id'],))]
                    frame = pd.DataFrame(bars)
                    actual_hash = payload_sha256(frame) if bars else None
                    batch_status = ('verified' if actual_hash == batch['payload_sha256'] == latest.get('payload_sha256')
                                    and batch['received_at'] == latest.get('received_at')
                                    and batch['source'] == provenance.get('source')
                                    and batch['dataset'] == 'ohlcv' and batch['frequency'] == '1d'
                                    and batch['adjustment_contract_id'] == latest.get('adjustment_contract_id')
                                    else 'batch_mismatch')
                    by_day = {str(b['timestamps'])[:10]: b for b in bars}
                    def same_values(record):
                        bar = by_day.get(str(record.get('date'))[:10])
                        if not bar:
                            return False
                        for field in ('open', 'high', 'low', 'close', 'volume', 'amount'):
                            a, b = record.get(field), bar.get(field)
                            if a is None or b is None:
                                if a is not b:
                                    return False
                            elif not math.isclose(float(a), float(b), rel_tol=1e-10, abs_tol=1e-8):
                                return False
                        return True
                    window_status = 'matched' if records and all(map(same_values, records)) else 'not_matched'
                try:
                    received = datetime.fromisoformat(str(latest.get('received_at')).replace('Z', '+00:00'))
                    generated = datetime.fromisoformat(str(forecast.get('generated_at')).replace('Z', '+00:00'))
                    receipt_before_forecast = received.utcoffset() is not None and received <= generated
                except (TypeError, ValueError):
                    receipt_before_forecast = False
                # Recompute only the price-derived portion of risk from the actual frozen records.
                partial = None
                if (snapshot_status == 'hash_valid' and batch_status == 'verified'
                        and window_status == 'matched' and receipt_before_forecast and records):
                    frame = pd.DataFrame(records).rename(columns={'date': 'timestamps'})
                    tech, td = scorer._score_technical_analysis(code, frame)
                    momentum, md = scorer._score_momentum(code, frame)
                    changes = scorer._calculate_price_changes(frame)
                    inputs = {'stock_code': code, 'scores': {'technical': tech, 'position_timing': momentum},
                              'details': {'technical': td, 'momentum': md, 'price_changes': changes},
                              'review_evidence': {}}
                    baseline = build_review_context(inputs)
                    polluted = {**inputs, 'llm_analysis': {'stance': 'external_canary'},
                                'llm_predicted_kline': {'direction': 'external_canary'}}
                    compared = build_review_context(polluted)
                    assert baseline == compared, code
                    partial = baseline.get('risk')
                # Exercise local fact rendering with the actual stored result, without a model call.
                before = json.dumps(stock, sort_keys=True, ensure_ascii=False)
                facts = _make_facts(stock)
                first = next((f for f in facts if f.get('label') == '规则风险分/等级'), None)
                assert first is not None, code
                rendered, error = _validate_output({'items': [{'template_id': 'fact_record',
                    'fact_ids': [first['id']], 'tag': 'observation'}]} if first else {'items': []}, facts)
                assert rendered and error is None and json.dumps(stock, sort_keys=True, ensure_ascii=False) == before
                clean = review_display_copy(stock)
                formatted = review_display_copy({**stock, 'quick_review_summary': rendered})
                judgment_fields = ('risk', 'risk_band', 'risk_factors', 'daily_forecast',
                                   'short_heat', 'short_term_rank_percentile', 'admission')
                assert all(clean.get(k) == formatted.get(k) for k in judgment_fields), code
                dirty = review_display_copy({**stock, 'llm_analysis': {'stance': 'external_canary'},
                                             'llm_predicted_kline': {'direction': 'external_canary'}})
                assert clean == dirty, code
                rank = cohort.get(code)
                rank_match = bool(rank and m1_row_matches_price(rank, latest, records[-1]['close'], '2026-12-14')) if records else False
                admission = stock.get('admission') or {}
                security = stock.get('security_status') or {}
                rows.append({'code': code, 'snapshot': snapshot_status, 'latest_batch': batch_status,
                    'window': window_status, 'received_before_forecast': receipt_before_forecast,
                    'frozen_rows': len(records),
                    'source': provenance.get('source'), 'received_at': latest.get('received_at'),
                    'adjustment_mode': provenance.get('adjustment_mode'),
                    'basis_reference': provenance.get('basis_reference'),
                    'basis_status': provenance.get('basis_reference_status'),
                    'contract_id': latest.get('adjustment_contract_id'),
                    'forecast_generated_at': forecast.get('generated_at'), 'identity': security.get('status'),
                    'identity_date': security.get('trade_date'), 'identity_source': security.get('source'),
                    'stored_short_rank': stock.get('short_term_rank_percentile'),
                    'stored_checks': admission.get('checks'),
                    'same_pool_rank': 'verified' if rank_match else rank_error or 'input_mismatch_or_absent',
                    'stored_risk': stock.get('risk'), 'price_only_risk': partial,
                    'stored_eligible': admission.get('eligible'), 'admission_reasons': admission.get('reasons'),
                    'evidence_valid': (stock.get('evidence') or {}).get('valid_count'),
                    'local_fact_rendered': bool(rendered), 'pollution_comparison': 'equal'})
            for guard in reversed(guards):
                guard.stop()
            assert not attempts, attempts
            print(json.dumps({'job': '10249af1edac', 'started_at': job['started_at'],
                'finished_at': job['finished_at'], 'pit_feature_cutoff_at': params.get('pit_feature_cutoff_at'),
                'rank_error': rank_error, 'external_attempts': len(attempts),
                'market_scan': market_scan, 'rows': rows},
                ensure_ascii=True, separators=(',', ':')))


if __name__ == '__main__':
    main()
