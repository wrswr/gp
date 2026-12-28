"""Daily research data service: verified local coverage first, free sources for gaps.

Provider adapters fetch; repositories persist; this service chooses reuse/fill.
It does not synthesize sessions, merge unknown adjustment bases, or handle news.
"""
from __future__ import annotations
import hashlib
import json
import logging
import math
import sqlite3
import threading
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import pandas as pd

FREE_SOURCES = ('sina', 'pingan_terminal', 'eastmoney', 'tencent')
FETCH_SOURCES = (*FREE_SOURCES, 'efinance', 'baostock', 'tushare', 'jvquant')
# Tongdaxin is a local, immutable observation source; it has no online adapter.
ALL_SOURCES = (*FETCH_SOURCES, 'tongdaxin_terminal')
_locks = [threading.Lock() for _ in range(64)]
logger = logging.getLogger(__name__)


class SecuritySuspendedError(RuntimeError):
    """Provider explicitly reports suspension; not a missing-price repair job."""


def get_latest_security_status(code):
    """Return the latest persisted security trading-status evidence, if known.

    This is a read-only lookup. A missing table/row remains unknown; it is never
    converted to tradable or suspended by inference.
    """
    import sqlite3
    normalized = str(code or '').strip().split('.')[0].zfill(6)
    if len(normalized) != 6 or not normalized.isdigit():
        return None
    try:
        from data_store.connection import get_conn
        row = get_conn().execute(
            '''SELECT trade_date,source,status,received_at
               FROM security_daily_status WHERE code=?
               ORDER BY trade_date DESC,received_at DESC LIMIT 1''',
            (normalized,),
        ).fetchone()
    except (sqlite3.OperationalError, sqlite3.DatabaseError):
        return None
    if not row:
        return None
    raw_status = str(row['status'] if isinstance(row, sqlite3.Row) else row[2]).strip()
    trade_date = row['trade_date'] if isinstance(row, sqlite3.Row) else row[0]
    source = row['source'] if isinstance(row, sqlite3.Row) else row[1]
    received_at = row['received_at'] if isinstance(row, sqlite3.Row) else row[3]
    label = {'0': 'suspended', '1': 'tradable'}.get(raw_status, 'unknown')
    return {
        'status': label,
        'status_code': raw_status,
        'trade_date': str(trade_date or ''),
        'source': str(source or 'unknown'),
        'received_at': str(received_at or ''),
    }


def _rights_source(source):
    return {'tushare': 'tushare_pro', 'efinance': 'eastmoney'}.get(source, source)


def _require_contract_rights(contract, purpose):
    """Check every primary source behind a locally derived QFQ stream."""
    from data_store.source_rights_gate import require_source_rights

    if contract.get('source') == 'pingan_tdx_qfq_bridge':
        for source in ('pingan_terminal', 'tongdaxin_terminal'):
            require_source_rights(source, 'ohlcv', purpose, frequency='1d')
        return
    if (contract.get('source') == 'tencent'
            and contract.get('provider') == 'tencent_ifzq_qfqday_range'):
        require_source_rights('tencent', 'ohlcv', purpose, frequency='1d')
        params = contract.get('parameters') or {}
        turnover_sources = {
            'baostock_daily_raw': 'baostock',
            'sohu_daily_raw': 'sohu',
            'tushare_daily_raw': 'tushare_pro',
        }
        for field in ('volume_source', 'amount_source'):
            source_id = turnover_sources.get(params.get(field))
            if source_id:
                require_source_rights(source_id, 'ohlcv', purpose, frequency='1d')
        anchor_sources = {
            'sina': 'sina', 'tushare_pro': 'tushare_pro', 'baostock': 'baostock',
        }
        anchor_source = anchor_sources.get(params.get('raw_anchor_source_id'))
        if anchor_source:
            require_source_rights(anchor_source, 'ohlcv', purpose, frequency='1d')
        identity_source = params.get('latest_is_st_source_id')
        if identity_source == 'sina':
            require_source_rights('sina', 'quote', purpose, frequency='realtime')
        return
    require_source_rights(
        _rights_source(contract.get('source')), 'ohlcv', purpose, frequency='1d'
    )


def _pingan_export_anchor(contract):
    params = contract.get('parameters') or {}
    anchor = params.get('adjustment_anchor_date')
    if not isinstance(anchor, str):
        return None
    try:
        anchor_day = datetime.strptime(anchor, '%Y-%m-%d').date().isoformat()
    except ValueError:
        return None
    if (anchor != anchor_day
            or contract.get('basis_reference') != f'front_adjusted_as_of_{anchor_day}'
            or params.get('included_completed_session') != anchor_day
            or params.get('requested_end') != anchor_day
            or params.get('excluded_incomplete_session') == anchor_day):
        return None
    return anchor_day


def _is_sqlite_lock_error(exc):
    """Return whether SQLite rejected a read because another connection held a lock."""
    code = getattr(exc, 'sqlite_errorcode', None)
    if isinstance(code, int) and (code & 0xFF) in (
        getattr(sqlite3, 'SQLITE_BUSY', 5), getattr(sqlite3, 'SQLITE_LOCKED', 6),
    ):
        return True
    message = str(exc).strip().lower()
    return 'locked' in message or 'busy' in message


def _aware_datetime(value):
    """Parse an exact timezone-aware availability timestamp; a date is not enough for PIT."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if len(text) <= 10:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _amount_needs_supplement(amount, volume) -> bool:
    """A zero turnover with traded/unknown volume is invalid, not a real observation."""
    try:
        if amount is None or pd.isna(amount):
            return True
        amount_value = float(amount)
        if not math.isfinite(amount_value) or amount_value < 0:
            return True
        if amount_value > 0:
            if volume is None or pd.isna(volume):
                return False
            volume_value = float(volume)
            return math.isfinite(volume_value) and volume_value == 0
        if volume is None or pd.isna(volume):
            return True
        volume_value = float(volume)
        if not math.isfinite(volume_value) or volume_value < 0:
            return True
    except (TypeError, ValueError, OverflowError):
        return True
    return amount_value == 0 and volume_value > 0


def fetch_source_daily(code, start, end, **kwargs):
    from data_store.ohlcv_fetch import _fetch_daily_with_provenance
    if kwargs.get('purpose', 'current_review') == 'current_review':
        from data_store.ohlcv_fetch import _to_iso_date
        from data_store.connection import readonly_conn

        start_day, end_day = _to_iso_date(start), _to_iso_date(end)
        if start_day == end_day:
            try:
                with readonly_conn() as conn:
                    status = _verified_suspension_schedule(
                        conn, str(code).strip().zfill(6), [start_day.replace('-', '')],
                        start_day, end_day, 'current_review',
                    ) if conn is not None else {}
            except (sqlite3.Error, OSError):
                status = {}
            if start_day in (status.get('suspended_sessions') or []):
                return pd.DataFrame(columns=['timestamps', 'open', 'high', 'low', 'close', 'volume', 'amount']), {
                    'source': 'unknown', 'permission_state': 'verified_suspended',
                    'source_attempts': [{
                        'source': 'security_daily_status', 'status': 'verified_suspended',
                        'trade_date': start_day, 'row_count': 0,
                    }],
                    'attempted_sources': [], 'skipped_sources': [],
                    'adjustment_contract': {
                        'provider': 'unknown', 'adjustment_mode': 'unknown',
                        'parameters': {}, 'basis_reference_status': 'unknown',
                        'basis_reference': None,
                    },
                    'requested_start': start_day, 'requested_end': end_day,
                }
            if start_day in (status.get('status_conflict_sessions') or []):
                return pd.DataFrame(columns=['timestamps', 'open', 'high', 'low', 'close', 'volume', 'amount']), {
                    'source': 'unknown', 'permission_state': 'market_status_conflict',
                    'source_attempts': [{
                        'source': 'security_daily_status', 'status': 'market_status_conflict',
                        'trade_date': start_day, 'row_count': 0,
                    }],
                    'attempted_sources': [], 'skipped_sources': [],
                    'adjustment_contract': {
                        'provider': 'unknown', 'adjustment_mode': 'unknown',
                        'parameters': {}, 'basis_reference_status': 'unknown',
                        'basis_reference': None,
                    },
                    'requested_start': start_day, 'requested_end': end_day,
                }
    source_order = kwargs.get('source_order')
    if source_order is None:
        from data_store.daily_source_preferences import load_daily_priority
        source_order = load_daily_priority()
    kwargs['source_order'] = tuple(s for s in source_order if s in FETCH_SOURCES)
    kwargs['require_policy'] = True
    return _fetch_daily_with_provenance(code, start, end, **kwargs)


def get_eod_batch(day, roster, **kwargs):
    from data_store.eod_market_data_adapter import fetch_eod_daily_batch
    return fetch_eod_daily_batch(day, roster, **kwargs)


def _verified_suspension_schedule(conn, code, expected, start, end, purpose, received_before=None):
    """Exclude only authorized, provider-reported suspensions from bar coverage."""
    if not expected:
        return {
            'scheduled_session_count': 0,
            'suspended_session_count': 0,
            'suspended_sessions': [],
            'status_conflict_sessions': [],
        }
    from collections import defaultdict
    from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

    expected_days = set(expected)
    try:
        rows = conn.execute(
            '''SELECT trade_date,source,status FROM security_daily_status
               WHERE code=? AND trade_date BETWEEN ? AND ? AND status IN ('0','1') AND (? IS NULL OR julianday(received_at)<=julianday(?))
               ORDER BY trade_date,source''',
            (code, start, end, received_before, received_before),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []

    statuses_by_day = defaultdict(set)
    rights_by_source = {}
    for trade_date, source, status in rows:
        day = str(trade_date or '').replace('-', '')[:8]
        if day not in expected_days or not source:
            continue
        if source not in rights_by_source:
            try:
                require_source_rights(_rights_source(source), 'ohlcv', purpose, frequency='1d')
                rights_by_source[source] = True
            except SourceRightsBlocked:
                rights_by_source[source] = False
        if not rights_by_source[source]:
            continue
        statuses_by_day[day].add(str(status).strip())

    suspended = sorted(day for day, states in statuses_by_day.items() if states == {'0'})
    conflicts = sorted(day for day, states in statuses_by_day.items() if states == {'0', '1'})
    return {
        'scheduled_session_count': len(expected),
        'suspended_session_count': len(suspended),
        'suspended_sessions': [f'{day[:4]}-{day[4:6]}-{day[6:]}' for day in suspended],
        'status_conflict_sessions': [f'{day[:4]}-{day[4:6]}-{day[6:]}' for day in conflicts],
    }


def _local(code, start, end, purpose, required_adjustment_mode=None, as_of=None,
           observation_cutoff_at=None):
    from data_store.connection import readonly_conn
    try:
        with readonly_conn() as conn:
            if conn is None:
                return None
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            required = {'ohlcv', 'ohlcv_canonical_basis', 'ohlcv_observation_batch', 'ohlcv_observation_bar'}
            if not required.issubset(tables):
                return None
            return _local_from_connection(
                code, start, end, purpose, conn, required_adjustment_mode, as_of=as_of,
                observation_cutoff_at=observation_cutoff_at,
            )
    except sqlite3.OperationalError as exc:
        if not _is_sqlite_lock_error(exc):
            raise
        from data_store.ohlcv_fetch import DailyRangeUnavailableError
        raise DailyRangeUnavailableError(
            '本地行情读取遇到 SQLite 并发锁；覆盖状态未知，未返回部分数据，请稍后重试'
        ) from exc


def _local_from_connection(code, start, end, purpose, conn, required_adjustment_mode=None,
                           as_of=None, observation_cutoff_at=None):
    historical_cutoff = _aware_datetime(as_of) if purpose == "historical_research" else None
    frozen_cutoff = _aware_datetime(observation_cutoff_at)
    if observation_cutoff_at is not None and frozen_cutoff is None:
        return None
    receipt_cutoffs = [item for item in (historical_cutoff, frozen_cutoff) if item is not None]
    receipt_cutoff = min(receipt_cutoffs) if receipt_cutoffs else None
    received_before = receipt_cutoff.astimezone(timezone.utc).isoformat() if receipt_cutoff else None
    from data_store import ohlcv_repo, ohlcv_fetch, data_coverage_repo
    from data_store.source_rights_gate import require_source_rights
    # Cache reads must not initialize or extend a calendar in another writer
    # connection while the read connection is still open.
    from data_store.official_calendar import calendar_rows
    local_days = {str(row[0]): int(row[1]) for row in conn.execute(
        'SELECT cal_date,is_open FROM trade_calendar WHERE cal_date BETWEEN ? AND ?',
        (start.replace('-', ''), end.replace('-', '')))}
    dates = pd.date_range(start=start, end=end, freq='D').strftime('%Y%m%d').tolist()
    if all(day in local_days for day in dates):
        expected = [day for day in dates if local_days[day] == 1]
    else:
        rows, schedule = calendar_rows(start, end)
        if not rows or any(day in local_days and local_days[day] != value for day, value in rows):
            return None
        expected = [day for day, value in rows if value == 1]
    status_coverage = _verified_suspension_schedule(conn, code, expected, start, end, purpose, received_before=received_before)
    suspended_compact = {day.replace('-', '') for day in status_coverage['suspended_sessions']}
    expected = [day for day in expected if day not in suspended_compact]
    row = conn.execute('SELECT adjustment_contract_json FROM ohlcv_canonical_basis WHERE code=? AND frequency=?', (code,'1d')).fetchone()
    contract = json.loads(row[0]) if row else {}
    def known_raw(c):
        return (c.get('adjustment_mode')=='raw' and c.get('basis_reference_status')=='known'
                and c.get('basis_reference')=='unadjusted' and c.get('source') in ALL_SOURCES)

    def known_qfq(c):
        base = (c.get('adjustment_mode') == 'qfq'
                and c.get('basis_reference_status') == 'known'
                and str(c.get('basis_reference') or '').startswith('front_adjusted_as_of_'))
        if not base:
            return False
        params = c.get('parameters') or {}
        if (c.get('source') == 'eastmoney' and c.get('provider') == 'eastmoney'):
            anchor = params.get('adjustment_anchor_date')
            return (purpose == 'current_review'
                    and isinstance(anchor, str) and anchor <= anchor_cutoff
                    and c.get('basis_reference') == f'front_adjusted_as_of_{anchor}'
                    and params.get('included_completed_session') == anchor
                    and params.get('verification') == 'eastmoney-qfq-reconciled-v1'
                    and params.get('frequency') == '1d')
        if c.get('source') == 'baostock' and c.get('provider') == 'baostock':
            anchor = params.get('adjustment_anchor_date')
            return (purpose == 'current_review'
                    and isinstance(anchor, str) and anchor <= anchor_cutoff
                    and c.get('basis_reference') == f'front_adjusted_as_of_{anchor}'
                    and params.get('included_completed_session') == anchor
                    and params.get('verification') == 'baostock-qfq-reconciled-v1'
                    and params.get('adjustflag') == '2'
                    and params.get('frequency') == '1d')
        if c.get('source') == 'tushare' and c.get('provider') == 'tushare_pro_bar':
            anchor = params.get('adjustment_anchor_date')
            return (purpose == 'current_review'
                    and isinstance(anchor, str) and anchor <= anchor_cutoff
                    and c.get('basis_reference') == f'front_adjusted_as_of_{anchor}'
                    and params.get('included_completed_session') == anchor
                    and params.get('verification') == 'tushare-qfq-reconciled-v1'
                    and params.get('adj') == 'qfq'
                    and params.get('freq') == 'D'
                    and params.get('frequency') == '1d')
        if c.get('source') == 'tencent' and c.get('provider') == 'tencent_ifzq_qfqday':
            anchor = params.get('adjustment_anchor_date')
            return (purpose == 'current_review'
                    and isinstance(anchor, str) and anchor <= anchor_cutoff
                    and c.get('basis_reference') == f'front_adjusted_as_of_{anchor}'
                    and params.get('included_completed_session') == anchor
                    and params.get('verification') == 'tencent-ifzq-qfqday-reconciled-v1'
                    and params.get('fq') == 'qfq'
                    and params.get('raw_anchor_source') in {
                        'tushare_pro_daily', 'tushare_daily_observation',
                        'baostock_daily_observation',
                    }
                    and params.get('raw_anchor_price_match') is True
                    and params.get('raw_anchor_trade_date') == anchor
                    and params.get('frequency') == '1d')
        if (c.get('source') == 'tencent'
                and c.get('provider') in {'tencent_ifzq_qfqday_range', 'tencent'}):
            anchor = params.get('adjustment_anchor_date')
            turnover_digest = str(params.get('raw_turnover_payload_sha256') or '').lower()
            provider_digest = str(params.get('provider_response_sha256') or '').lower()
            raw_anchor_digest = str(params.get('raw_anchor_payload_sha256') or '').lower()
            try:
                anchor_volume_difference = float(params.get('volume_rounding_difference_shares'))
            except (TypeError, ValueError, OverflowError):
                anchor_volume_difference = None
            turnover_source_id = str(params.get('raw_turnover_source_id') or '').strip().lower()
            turnover_contract = {
                'baostock': 'baostock_daily_raw',
                'sohu': 'sohu_daily_raw',
                'tushare': 'tushare_daily_raw',
            }.get(turnover_source_id)
            try:
                turnover_row_count = int(params.get('raw_turnover_row_count') or 0)
            except (TypeError, ValueError, OverflowError):
                turnover_row_count = 0
            turnover_verified = (
                turnover_contract is not None
                and params.get('volume_source') == turnover_contract
                and params.get('amount_source') == turnover_contract
                and turnover_row_count > 0
                and len(turnover_digest) == 64
                and all(char in '0123456789abcdef' for char in turnover_digest)
                and str(params.get('raw_turnover_observed_end') or '') == anchor
            )
            anchored_price_range_verified = (
                len(provider_digest) == 64
                and all(char in '0123456789abcdef' for char in provider_digest)
                and len(raw_anchor_digest) == 64
                and all(char in '0123456789abcdef' for char in raw_anchor_digest)
                and bool(params.get('raw_anchor_batch_id'))
                and anchor_volume_difference is not None
                and math.isfinite(anchor_volume_difference)
                and abs(anchor_volume_difference) <= 100.01
            )
            return (purpose == 'current_review'
                    and isinstance(anchor, str) and anchor <= anchor_cutoff
                    and c.get('basis_reference') == f'front_adjusted_as_of_{anchor}'
                    and params.get('included_completed_session') == anchor
                    and params.get('verification') == 'tencent-qfq-range-same-day-raw-anchor-v1'
                    and params.get('fq') == 'qfq'
                    and params.get('current_review_only') is True
                    and params.get('raw_anchor_source_id') in {'sina', 'tushare', 'baostock'}
                    and params.get('raw_anchor_price_match') is True
                    and params.get('raw_anchor_trade_date') == anchor
                    and params.get('frequency') == '1d'
                    and (turnover_verified or anchored_price_range_verified))
        if (c.get('source') == 'pingan_tdx_qfq_bridge'
                and c.get('provider') == 'lumo_verified_pingan_tdx_qfq_bridge'
                and params.get('adjustment_anchor_date') == '2026-11-19'
                and params.get('method') == 'rebase_tdx_qfq_to_pingan_next_session_reference'
                and params.get('frequency') == '1d'):
            return True
        if (c.get('source') == 'tongdaxin_terminal'
                and c.get('provider') == 'tongdaxin_desktop_terminal'):
            return True
        return (c.get('source') == 'pingan_terminal'
                and c.get('provider') == 'pingan_desktop_terminal'
                and params.get('adjustment_label') == '前复权'
                and params.get('export_interface') == '平安证券日线数据导出'
                and _pingan_export_anchor(c) is not None
                and params.get('frequency') == '1d')

    anchor_cutoff = str(as_of or end)[:10]

    def qfq_anchor_within_asof(c):
        params = c.get('parameters') or {}
        anchor = str(
            params.get('adjustment_anchor_date')
            or str(c.get('basis_reference') or '').removeprefix('front_adjusted_as_of_')
        )[:10]
        return bool(anchor and anchor <= anchor_cutoff)

    def usable_observation_contract(candidate):
        if required_adjustment_mode == 'qfq':
            if known_qfq(candidate) and qfq_anchor_within_asof(candidate):
                return True
            # These provider parameters identify the QFQ method, but do not
            # independently establish the series' adjustment reference date.
            # Reuse only for a current review, surface the unknown basis in
            # metadata, and keep it ineligible for canonical merge, matured
            # labels, and backtests. This also prevents a successful immutable
            # adapter batch from being fetched again on every score attempt.
            params = candidate.get('parameters') or {}
            return (
                purpose == 'current_review'
                and candidate.get('adjustment_mode') == 'qfq'
                and candidate.get('basis_reference_status') == 'unknown'
                and (
                    (
                        candidate.get('source') == 'baostock'
                        and candidate.get('provider') == 'baostock_query_history_k_data_plus'
                        and params.get('adjustflag') == '2'
                    )
                    or (
                        candidate.get('source') in {'eastmoney', 'efinance'}
                        and candidate.get('provider') == 'eastmoney'
                        and str(params.get('fqt')) == '1'
                        and str(params.get('klt')) == '101'
                        and (candidate.get('source') != 'efinance'
                             or params.get('client') == 'efinance')
                    )
                    or (
                        candidate.get('source') == 'tencent'
                        and candidate.get('provider') == 'tencent_ifzq_qfqday_range'
                        and params.get('fq') == 'qfq'
                        and params.get('range_limit') == 600
                        and params.get('current_review_only') is True
                    )
                )
            )
        if known_raw(candidate):
            return True
        # Current review may use an already acquired public-source series even
        # when its adjustment basis is not documented. Keep that series isolated
        # by its exact contract ID and surface the uncertainty in metadata; never
        # promote it into canonical OHLCV or use it for historical/OOS validation.
        return (
            required_adjustment_mode is None
            and purpose == 'current_review'
            and candidate.get('source') in ALL_SOURCES
            and str(candidate.get('provider') or '').strip().lower() not in ('', 'unknown')
            and str(candidate.get('adjustment_mode') or 'unknown').strip().lower()
                in ('raw', 'qfq', 'hfq', 'unknown')
        )

    def best_observation_stream(minimum_coverage=0):
        headers = conn.execute(
            '''SELECT adjustment_contract_json,adjustment_contract_id,received_at
               FROM ohlcv_observation_batch WHERE code=? AND frequency='1d'
                 AND fetch_status='success' AND observed_start<=? AND observed_end>=? AND (? IS NULL OR julianday(received_at)<=julianday(?))
               ORDER BY received_at DESC,batch_id DESC''',
            (code,end+' 23:59:59',start,received_before,received_before),
        ).fetchall()
        checked = set()
        candidates = []
        for header in headers:
            try:
                candidate_contract = json.loads(header[0])
            except (TypeError, ValueError):
                continue
            contract_id = header[1]
            if not contract_id or contract_id in checked or not usable_observation_contract(candidate_contract):
                continue
            checked.add(contract_id)
            records = conn.execute(
                '''SELECT o.ts AS timestamps,o.open,o.high,o.low,o.close,o.volume,o.amount,
                          b.batch_id,b.payload_sha256,b.received_at
                   FROM ohlcv_observation_bar o JOIN ohlcv_observation_batch b ON b.batch_id=o.batch_id
                   WHERE b.code=? AND b.frequency='1d' AND b.fetch_status='success'
                     AND b.adjustment_contract_id=? AND o.ts>=? AND o.ts<=?
                     AND (? IS NULL OR julianday(b.received_at)<=julianday(?))
                   ORDER BY b.received_at,b.batch_id''',
                (code,contract_id,start,end+' 23:59:59',received_before,received_before),
            ).fetchall()
            candidate = pd.DataFrame([dict(record) for record in records])
            if candidate.empty:
                continue
            candidate = _validated_local_frame(candidate,start,end)
            if candidate.empty:
                continue
            variants = candidate.drop_duplicates(
                subset=['timestamps', 'open', 'high', 'low', 'close', 'volume', 'amount'],
                keep='last',
            )
            conflict_count = variants.loc[
                variants['timestamps'].duplicated(keep=False), 'timestamps'
            ].nunique()
            if conflict_count:
                logger.warning(
                    'Ignoring inconsistent daily observations: code=%s source=%s contract=%s sessions=%d',
                    code, candidate_contract['source'], contract_id, conflict_count,
                )
                continue
            days = set(pd.to_datetime(candidate['timestamps']).dt.strftime('%Y%m%d'))
            coverage = len(set(expected) & days)
            if coverage < minimum_coverage:
                continue
            refs = candidate[['batch_id','payload_sha256','received_at']].drop_duplicates().to_dict('records')
            # Preserve the exact immutable observation which supplied each
            # selected daily bar. Aggregate batch references alone cannot prove
            # that a particular target-day candle came from a given batch.
            observation_ref_by_trade_date = {}
            for row in variants.to_dict(orient='records'):
                stamp = pd.to_datetime(row.get('timestamps'), errors='coerce')
                if pd.isna(stamp):
                    continue
                trade_date = stamp.date().isoformat()
                observation_ref_by_trade_date[trade_date] = {
                    'code': code,
                    'source': str(candidate_contract.get('source') or ''),
                    'trade_date': trade_date,
                    'batch_id': str(row.get('batch_id') or ''),
                    'payload_sha256': str(row.get('payload_sha256') or ''),
                    'received_at': str(row.get('received_at') or ''),
                }
            is_verified_raw = known_raw(candidate_contract)
            is_verified_qfq = known_qfq(candidate_contract)
            candidate_contract['_cache_storage'] = 'immutable_observation'
            candidate_contract['_adjustment_contract_id'] = str(contract_id)
            candidate_contract['_observation_batches'] = refs
            candidate_contract['_observation_ref_by_trade_date'] = observation_ref_by_trade_date
            last_bar = candidate.iloc[-1]
            candidate_contract['_latest_bar_observation'] = {
                'trade_date': str(last_bar['timestamps'])[:10],
                'batch_id': str(last_bar['batch_id']),
                'payload_sha256': str(last_bar['payload_sha256']),
                'received_at': str(last_bar['received_at']),
                'adjustment_contract_id': str(contract_id),
                'close': float(last_bar['close']),
            }
            candidate_contract['_basis_trust'] = (
                ('verified_derived_qfq_contract'
                 if candidate_contract.get('source') == 'pingan_tdx_qfq_bridge'
                 else 'verified_qfq_contract') if is_verified_qfq else
                ('verified_raw_contract' if is_verified_raw
                 else 'unverified_basis_accepted_for_current_review')
            )
            candidate = variants.drop(columns=['batch_id','payload_sha256','received_at']).sort_values('timestamps')
            # Keep candidate contracts separate; current review must not let a
            # slightly longer but older terminal range mask a fresh close.
            received_at = str(header[2] or '')
            latest_observation = str(candidate['timestamps'].max())[:10]
            source_priority = {
                'pingan_terminal': 0,
                'pingan_tdx_qfq_bridge': 0,
                'tongdaxin_terminal': 1,
            }.get(candidate_contract.get('source'), 2)
            candidates.append((coverage,is_verified_qfq,is_verified_raw,received_at,
                               candidate,candidate_contract,latest_observation,source_priority))
        if not candidates:
            return None
        if purpose == 'current_review':
            # Prefer the latest completed session first, then PingAn over the
            # local TDX fallback, then exchange-session coverage. Historical
            # research retains the original coverage-first selection policy.
            candidates.sort(key=lambda item: (
                item[6], -item[7], item[0], item[1], item[2], item[3]
            ), reverse=True)
        else:
            candidates.sort(key=lambda item: (
                item[0], item[1], item[2], -item[7], item[3],
            ), reverse=True)
        coverage, _qfq_verified, _raw_verified, _received, candidate, candidate_contract, _latest, _source_priority = candidates[0]
        _require_contract_rights(candidate_contract, purpose)
        return candidate, candidate_contract, coverage

    if not received_before and known_raw(contract) and required_adjustment_mode in (None, 'raw'):
        require_source_rights(_rights_source(contract['source']), 'ohlcv', purpose, frequency='1d')
        frame = pd.read_sql_query(
            "SELECT ts AS timestamps,open,high,low,close,volume,amount FROM ohlcv WHERE code=? AND frequency='1d' ORDER BY ts",
            conn, params=(code,))
    elif (not received_before and known_qfq(contract) and required_adjustment_mode == 'qfq'
          and qfq_anchor_within_asof(contract)):
        _require_contract_rights(contract, purpose)
        frame = pd.read_sql_query(
            "SELECT ts AS timestamps,open,high,low,close,volume,amount FROM ohlcv WHERE code=? AND frequency='1d' ORDER BY ts",
            conn, params=(code,))
    else:
        # No matching canonical basis is available. Select one contract stream by
        # exchange-session coverage instead of taking the newest, possibly tiny batch.
        selected = best_observation_stream()
        if selected is None:
            return None
        frame, contract, _coverage = selected

    frame = _validated_local_frame(frame, start, end)
    present = set(pd.to_datetime(frame['timestamps']).dt.strftime('%Y%m%d')) if not frame.empty else set()
    has_current_review_suffix = (
        purpose == 'current_review' and required_adjustment_mode == 'qfq'
        and contract.get('_basis_trust') == 'verified_qfq_contract'
        and bool(expected) and expected[-1] in present
        and len(set(expected) & present) >= 30
        and all(day in present for day in expected if day >= min(present))
    )
    if expected and not set(expected).issubset(present) and not has_current_review_suffix:
        # A longer single-source contract can be more useful than a newer short
        # stream. Fall back to the stream with the highest session coverage,
        # but never merge rows across different contracts.
        candidate = best_observation_stream(minimum_coverage=len(present & set(expected)) + 1)
        if candidate is not None:
            frame, contract, _coverage = candidate
    return frame, expected, contract, status_coverage


def get_verified_qfq_target_observation(code, target_date, *, verification_at=None):
    """Read one exact, already-persisted target-session QFQ bar without fetching.

    This is a display-only reader. It never merges sources or fills a missing
    row, and returns the exact immutable batch reference selected by the local
    observation service.
    """
    import re
    raw_code = str(code or '').strip().split('.')[0]
    normalized = raw_code.zfill(6)
    if not re.fullmatch(r'\d{6}', normalized):
        return {'available': False, 'code': raw_code, 'records': [],
                'reason': 'invalid_stock_code', 'message': '股票代码无效。'}
    try:
        target = datetime.strptime(str(target_date or ''), '%Y-%m-%d').date()
    except (TypeError, ValueError, OverflowError):
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'invalid_target_date', 'message': '目标交易日格式无效。'}
    day = target.isoformat()
    cutoff = _aware_datetime(verification_at) if verification_at is not None else datetime.now(ZoneInfo('Asia/Shanghai'))
    if cutoff is None:
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'invalid_verification_time', 'message': '核验时点缺少有效时区。'}
    cutoff = cutoff.astimezone(ZoneInfo('Asia/Shanghai'))
    ready_after = datetime.combine(target, datetime.min.time(), tzinfo=ZoneInfo('Asia/Shanghai')).replace(
        hour=15, minute=5,
    )
    if cutoff < ready_after:
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'target_session_not_ready', 'message': '目标日尚未到盘后行情核验时点。'}

    try:
        local = _local(
            normalized, day, day, 'current_review', 'qfq', as_of=day,
            observation_cutoff_at=cutoff.isoformat(),
        )
    except Exception as exc:  # noqa: BLE001 — keep a precise read-only failure at the API boundary
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'local_observation_read_failed',
                'message': f'目标日本地观测读取失败：{type(exc).__name__}。'}
    if local is None:
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'no_verified_local_qfq_observation',
                'message': '本地没有截止核验时点前可用的已核验前复权目标日观测。'}
    frame, expected, contract, _status = local
    expected_days = [str(value).replace('-', '')[:8] for value in (expected or [])]
    if day.replace('-', '') not in expected_days:
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'target_session_not_verified_open',
                'message': '官方交易日历未确认目标日为应有开市日。'}
    if frame is None or len(frame) != 1:
        count = 0 if frame is None else int(len(frame))
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'target_bar_missing_or_ambiguous',
                'message': f'目标日有效行情数量为 {count}，缺失或存在重复冲突。'}

    contract = contract if isinstance(contract, dict) else {}
    params = contract.get('parameters') if isinstance(contract.get('parameters'), dict) else {}
    anchor = str(params.get('adjustment_anchor_date') or '').strip()[:10]
    basis = str(contract.get('basis_reference') or '')
    if (contract.get('adjustment_mode') != 'qfq'
            or contract.get('basis_reference_status') != 'known'
            or contract.get('_basis_trust') != 'verified_qfq_contract'
            or anchor != day
            or params.get('included_completed_session') != day
            or basis != f'front_adjusted_as_of_{day}'):
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'target_qfq_contract_unverified',
                'message': '目标日行情的前复权基准或来源合同未核验。'}

    refs_by_day = contract.get('_observation_ref_by_trade_date')
    ref = refs_by_day.get(day) if isinstance(refs_by_day, dict) else None
    source = str(contract.get('source') or '').strip().lower()
    if (not isinstance(ref, dict) or ref.get('code') != normalized
            or ref.get('trade_date') != day
            or str(ref.get('source') or '').strip().lower() != source
            or not ref.get('batch_id')
            or not re.fullmatch(r'[0-9a-f]{64}', str(ref.get('payload_sha256') or '').lower())):
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'target_observation_reference_missing',
                'message': '目标日行情缺少同股、同日、同来源批次的精确摘要引用。'}
    received = _aware_datetime(ref.get('received_at'))
    if received is None or received > cutoff or received < ready_after:
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'target_observation_receipt_out_of_window',
                'message': '目标日行情接收时点不在收盘后至当前核验时点之间。'}

    row = frame.iloc[0]
    try:
        values = {key: float(row[key]) for key in ('open', 'high', 'low', 'close')}
        if (not all(math.isfinite(value) and value > 0 for value in values.values())
                or values['high'] < max(values['open'], values['close'])
                or values['low'] > min(values['open'], values['close'])):
            raise ValueError('invalid_ohlc')
    except (KeyError, TypeError, ValueError, OverflowError):
        return {'available': False, 'code': normalized, 'records': [],
                'reason': 'target_ohlc_invalid', 'message': '目标日 OHLC 字段缺失或关系不合法。'}

    record = {'date': day, **values}
    for key in ('volume', 'amount'):
        try:
            value = float(row[key])
            record[key] = value if math.isfinite(value) and value >= 0 else None
        except (KeyError, TypeError, ValueError, OverflowError):
            record[key] = None
    public_ref = {key: ref.get(key) for key in (
        'code', 'source', 'trade_date', 'batch_id', 'payload_sha256', 'received_at',
    )}
    public_contract = {key: value for key, value in contract.items() if not str(key).startswith('_')}
    return {
        'available': True, 'code': normalized, 'period': 'daily',
        'purpose': 'verified_target_outcome', 'source': source,
        'source_observation_refs': [public_ref],
        'source_observation_ref_by_trade_date': {day: public_ref},
        'data_received_at': str(ref['received_at']), 'data_as_of': day,
        'data_stale': False, 'price_adjustment': 'qfq',
        'price_adjustment_evidence': basis, 'adjustment_contract': public_contract,
        'target_observation_status': 'verified', 'verification_at': cutoff.isoformat(),
        'records': [record], 'message': '已从本地不可变观测读取并核验目标日行情。',
    }


def _validated_local_frame(frame, start, end):
    if not frame.empty:
        stamps = pd.to_datetime(frame['timestamps'], errors='coerce')
        frame = frame.loc[(stamps >= pd.Timestamp(start)) & (stamps <= pd.Timestamp(end))].copy()
        valid = frame[['open','high','low','close','volume']].apply(pd.to_numeric, errors='coerce')
        import numpy as np
        mask = np.isfinite(valid).all(axis=1) & (valid[['open','high','low','close']] > 0).all(axis=1) & (valid['volume'] >= 0)
        mask &= (valid['low'] <= valid[['open','close']].min(axis=1)) & (valid['high'] >= valid[['open','close']].max(axis=1))
        frame = frame.loc[mask].copy()
    return frame




def _supplement_missing_amount(
    frame, code: str, *, purpose: str, cutoff_at=None, price_contract=None,
) -> dict:
    """Match authorized CNY turnover by exact code/date and verified share volume.

    Amount is invariant to price-adjustment basis; adjusted OHLC may differ from
    a raw or differently anchored QFQ observation. Keep every accepted source
    batch and price difference in the returned lineage.
    """
    contract = price_contract or {}
    parameters = contract.get("parameters") or {}
    tencent_rounded_volume = (
        purpose == "current_review"
        and contract.get("source") == "tencent"
        and contract.get("provider") == "tencent_ifzq_qfqday_range"
        and contract.get("adjustment_mode") == "qfq"
        and contract.get("basis_reference_status") == "known"
        and parameters.get("verification") == "tencent-qfq-range-same-day-raw-anchor-v1"
        and parameters.get("raw_anchor_price_match") is True
    )
    cutoff = _aware_datetime(cutoff_at)
    result = {"field": "amount", "requested": 0, "filled": 0, "unresolved": 0,
              "volume_reconciled": 0, "rows": []}
    if frame is None or frame.empty or "amount" not in frame.columns:
        return result
    missing_indexes = [
        index for index, value in frame["amount"].items()
        if _amount_needs_supplement(value, frame.loc[index].get("volume"))
    ]
    invalid_values = {}
    for index in missing_indexes:
        value = frame.at[index, "amount"]
        if value is not None and not pd.isna(value):
            invalid_values[index] = value
            frame.at[index, "amount"] = None
    result["requested"] = len(missing_indexes)
    result["unresolved"] = len(missing_indexes)
    if not missing_indexes:
        result["status"] = "complete"
        return result
    if cutoff is None:
        result.update({"status": "unavailable", "reason": "exact_timezone_aware_cutoff_required"})
        for index in missing_indexes:
            trade_date = str(frame.loc[index].get("timestamps") or "")[:10]
            item = {"trade_date": trade_date, "status": "unavailable",
                    "reason": "exact_timezone_aware_cutoff_required"}
            if index in invalid_values:
                item["original_invalid_value"] = invalid_values[index]
            result["rows"].append(item)
        return result
    result["cutoff_at"] = cutoff.isoformat()

    from data_store.connection import get_conn
    from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

    indexes_by_date: dict[str, list] = {}
    for index in missing_indexes:
        trade_date = str(frame.loc[index].get("timestamps") or "")[:10]
        if len(trade_date) == 10:
            indexes_by_date.setdefault(trade_date, []).append(index)
        else:
            item = {"trade_date": trade_date, "status": "unavailable", "reason": "trade_date_invalid"}
            if index in invalid_values:
                item["original_invalid_value"] = invalid_values[index]
            result["rows"].append(item)

    candidates_by_date: dict[str, list] = {}
    read_error = None
    if indexes_by_date:
        try:
            first_day, last_day = min(indexes_by_date), max(indexes_by_date)
            end_exclusive = (pd.Timestamp(last_day) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
            # One indexed interval read replaces one SQL query per missing date.
            # We still validate source, cutoff, contract and exact OHLCV per row below.
            candidates = get_conn().execute(
                """SELECT o.ts,b.batch_id,b.source,b.adjustment_contract_json,
                          b.adjustment_contract_id,b.payload_sha256,b.received_at,
                          o.open,o.high,o.low,o.close,o.volume,o.amount
                   FROM ohlcv_observation_bar o
                   JOIN ohlcv_observation_batch b ON b.batch_id=o.batch_id
                   WHERE b.code=? AND b.frequency='1d' AND o.ts>=? AND o.ts<?
                     AND b.fetch_status='success' AND b.adjustment_contract_status='known'
                     AND o.amount IS NOT NULL
                   ORDER BY b.received_at DESC,b.batch_id DESC""",
                (code, first_day, end_exclusive),
            ).fetchall()
            for candidate in candidates:
                trade_date = str(candidate[0] or "")[:10]
                if trade_date in indexes_by_date:
                    candidates_by_date.setdefault(trade_date, []).append(candidate)
        except Exception as exc:
            read_error = type(exc).__name__

    rights_by_source: dict[str, bool] = {}
    required_columns = (("open", 7), ("high", 8), ("low", 9), ("close", 10))
    for trade_date, indexes in indexes_by_date.items():
        date_candidates = candidates_by_date.get(trade_date, [])
        for index in indexes:
            row = frame.loc[index]
            if read_error:
                item = {"trade_date": trade_date, "status": "unavailable", "reason": "observation_read_failed",
                        "error_type": read_error}
                if index in invalid_values:
                    item["original_invalid_value"] = invalid_values[index]
                result["rows"].append(item)
                continue

            matching = []
            rejected_observations = []
            for candidate in date_candidates:
                source_id = str(candidate[2] or "")
                try:
                    contract = json.loads(candidate[3])
                except (TypeError, ValueError):
                    continue
                parameters = contract.get("parameters") or {}
                raw_amount_contract = (
                    contract.get("adjustment_mode") == "raw"
                    and contract.get("basis_reference_status") == "known"
                    and contract.get("basis_reference") == "unadjusted"
                )
                qfq_amount_contract = (
                    contract.get("adjustment_mode") == "qfq"
                    and contract.get("basis_reference_status") == "known"
                    and str(parameters.get("amount_unit") or "").strip().upper() == "CNY"
                )
                if not source_id or not (raw_amount_contract or qfq_amount_contract):
                    continue
                received_at = _aware_datetime(candidate[6])
                if received_at is None or received_at > cutoff:
                    continue
                if source_id not in rights_by_source:
                    try:
                        require_source_rights(_rights_source(source_id), "ohlcv", purpose, frequency="1d")
                        rights_by_source[source_id] = True
                    except SourceRightsBlocked:
                        rights_by_source[source_id] = False
                if not rights_by_source[source_id]:
                    continue
                try:
                    price_differences = {}
                    price_match = True
                    for field, column in required_columns:
                        if pd.notna(row.get(field)) and math.isfinite(float(candidate[column])):
                            difference = round(float(row[field]) - float(candidate[column]), 8)
                            price_differences[field] = difference
                            price_match = price_match and difference == 0.0
                    amount = float(candidate[12])
                    candidate_volume = float(candidate[11])
                    price_volume = float(row["volume"])
                    volume_difference = abs(price_volume - candidate_volume)
                    volume_matches = (
                        volume_difference == 0.0
                        or (
                            tencent_rounded_volume and price_volume > 0 and candidate_volume > 0
                            and price_volume % 100 == 0 and volume_difference <= 50.01
                        )
                    )
                    # Turnover is not price-adjusted. Same code/date plus a verified
                    # share-volume match is sufficient even when QFQ OHLC differs.
                    candidate_matches = volume_matches
                    amount_valid = (
                        math.isfinite(amount) and amount >= 0
                        and not (amount == 0 and candidate_volume > 0)
                        and not (amount > 0 and candidate_volume == 0)
                    )
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
                if candidate_matches and not amount_valid:
                    rejected_observations.append({
                        "source_id": source_id, "batch_id": str(candidate[1]),
                        "adjustment_contract_id": str(candidate[4]),
                        "payload_sha256": str(candidate[5]),
                        "received_at": received_at.isoformat(),
                        "raw_amount": amount, "raw_volume": candidate_volume,
                        "reason": (
                            "zero_amount_with_positive_volume" if amount == 0 and candidate_volume > 0
                            else "positive_amount_with_zero_volume" if amount > 0 and candidate_volume == 0
                            else "amount_invalid"
                        ),
                    })
                elif candidate_matches:
                    matching.append({
                        "amount": amount, "volume": candidate_volume, "source_id": source_id,
                        "amount_unit": "CNY" if raw_amount_contract else parameters.get("amount_unit"),
                        "amount_source_adjustment_mode": contract.get("adjustment_mode"),
                        "price_match": price_match,
                        "price_differences": price_differences,
                        "volume_difference_shares": volume_difference,
                        "batch_id": str(candidate[1]),
                        "adjustment_contract_id": str(candidate[4]),
                        "payload_sha256": str(candidate[5]),
                        "received_at": received_at.isoformat(),
                    })

            if matching:
                observed_amounts = [float(item["amount"]) for item in matching]
                spread = max(observed_amounts) - min(observed_amounts)
                tolerance = max(1000.0, max(abs(value) for value in observed_amounts) * 1e-6)
                source_priority = {
                    "tushare": 0, "eastmoney": 1, "baostock": 2,
                    "tongdaxin_terminal": 3, "pingan_terminal": 4, "sina": 5,
                }
                # Keep a provider's observed value; never average or synthesize
                # turnover. Prefer full-precision API output, then terminal data.
                selected = min(
                    enumerate(matching),
                    key=lambda pair: (source_priority.get(pair[1]["source_id"], 99), pair[0]),
                )[1]
                if spread <= tolerance:
                    amount = float(selected["amount"])
                    frame.at[index, "amount"] = amount
                    result["filled"] += 1
                    result["unresolved"] -= 1
                    item = {
                        "trade_date": trade_date, "status": "filled", "amount": amount,
                        "observations": matching, "rejected_observations": rejected_observations,
                        "reconciliation": {
                            "method": "observed_source_values_within_rounding_tolerance",
                            "selected_source": selected["source_id"],
                            "source_count": len({entry["source_id"] for entry in matching}),
                            "max_difference_cny": round(spread, 3),
                            "tolerance_cny": round(tolerance, 3),
                        },
                    }
                    if tencent_rounded_volume:
                        provider_volume = float(frame.at[index, "volume"])
                        observed_volume = float(selected["volume"])
                        frame.at[index, "volume"] = observed_volume
                        result["volume_reconciled"] += 1
                        item["volume_reconciliation"] = {
                            "method": "exact_observed_source_volume",
                            "source": selected["source_id"],
                            "provider_volume": provider_volume,
                            "observed_volume": observed_volume,
                            "difference_shares": round(provider_volume - observed_volume, 4),
                        }
                else:
                    item = {"trade_date": trade_date, "status": "conflict",
                            "reason": "authorized_sources_disagree_beyond_rounding_tolerance",
                            "max_difference_cny": round(spread, 3),
                            "tolerance_cny": round(tolerance, 3),
                            "observations": matching,
                            "rejected_observations": rejected_observations}
            elif rejected_observations:
                item = {"trade_date": trade_date, "status": "unavailable",
                        "reason": "only_invalid_source_amount_values",
                        "rejected_observations": rejected_observations}
            else:
                item = {"trade_date": trade_date, "status": "unavailable",
                        "reason": "observation_read_failed" if read_error else "no_authorized_exact_bar_observation"}
            if index in invalid_values:
                item["original_invalid_value"] = invalid_values[index]
            result["rows"].append(item)

    result["status"] = "complete" if result["unresolved"] == 0 else ("partial" if result["filled"] else "unavailable")
    return result


def get_daily(code, start, end, *, purpose='current_review', allow_fetch=True, total_timeout_seconds=45,
              as_of=None, required_adjustment_mode='qfq', allow_partial=False,
              source_order=None, observation_cutoff_at=None):
    from data_store import ohlcv_fetch, data_coverage_repo
    from data_store.kline_range_contract import validate_purpose
    purpose = validate_purpose(purpose)
    required_adjustment_mode = (str(required_adjustment_mode).strip().lower()
                                if required_adjustment_mode is not None else None)
    if required_adjustment_mode not in (None, 'raw', 'qfq'):
        raise ValueError('required_adjustment_mode must be raw, qfq, or None')
    if total_timeout_seconds <= 0:
        raise ValueError('total_timeout_seconds must be positive')
    if observation_cutoff_at is not None:
        frozen_cutoff = _aware_datetime(observation_cutoff_at)
        if frozen_cutoff is None:
            raise ValueError('observation_cutoff_at must be timezone-aware')
        if allow_fetch:
            raise ValueError('frozen observation reads cannot enable online fetch')
    else:
        frozen_cutoff = None
    code = str(code).strip().split('.')[0].zfill(6)
    if len(code) != 6 or not code.isdigit():
        raise ValueError('invalid stock code')
    start = ohlcv_fetch._to_iso_date(start)
    end = ohlcv_fetch._to_iso_date(end)
    # EOD research uses completed sessions only; intraday quotes are separate.
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    if as_of is not None:
        supplement_cutoff = _aware_datetime(as_of)
        # Current review receives a completed session date from the scorer.
        # Bound date-only supplementation to that day's end and request time;
        # historical_research still requires an exact point-in-time timestamp.
        if supplement_cutoff is None and purpose == 'current_review' and len(str(as_of).strip()) <= 10:
            cutoff_day = ohlcv_fetch._to_iso_date(as_of)
            if cutoff_day:
                day_end = (
                    pd.Timestamp(cutoff_day, tz='Asia/Shanghai')
                    + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
                ).to_pydatetime()
                supplement_cutoff = min(now, day_end)
    elif purpose == 'historical_research':
        # A historical date without its exact information cutoff cannot safely
        # consume a later-arriving supplemental observation.
        supplement_cutoff = None
    else:
        supplement_cutoff = now
    if frozen_cutoff is not None:
        supplement_cutoff = min(supplement_cutoff, frozen_cutoff) if supplement_cutoff else frozen_cutoff
    latest = now.date() if now.hour >= 16 else (pd.Timestamp(now.date()) - pd.Timedelta(days=1)).date()
    end = min(end, latest.isoformat())
    if as_of is not None:
        try:
            cutoff_day = pd.Timestamp(as_of)
            if cutoff_day.tzinfo is not None:
                cutoff_day = cutoff_day.tz_convert('Asia/Shanghai')
            end = min(end, cutoff_day.date().isoformat())
        except (TypeError, ValueError, OverflowError) as exc:
            raise ohlcv_fetch.DailyRangeUnavailableError('历史行情查询时点无效') from exc
    if start > end:
        raise ohlcv_fetch.DailyRangeUnavailableError('所选区间尚无已完成日线，等待收盘后采集')
    historical_status_cutoff = _aware_datetime(as_of) if purpose == "historical_research" else None
    historical_status_received_before = historical_status_cutoff.astimezone(timezone.utc).isoformat() if historical_status_cutoff else None

    if start == end:
        from data_store.connection import get_conn
        from data_store.source_rights_gate import require_source_rights
        import sqlite3
        try:
            status = get_conn().execute(
                'SELECT source,status FROM security_daily_status WHERE code=? AND trade_date=? AND (? IS NULL OR julianday(received_at)<=julianday(?)) ORDER BY received_at DESC LIMIT 1',
                (code,start,historical_status_received_before,historical_status_received_before)).fetchone()
        except sqlite3.OperationalError:
            status = None
        if status and status[1] == '0':
            require_source_rights(_rights_source(status[0]),'ohlcv',purpose,frequency='1d')
            raise SecuritySuspendedError(f'{code} {start}：{status[0]}返回停牌状态，不生成正常交易日行情')
    key = int(hashlib.sha256(f'{code}:{start}:{end}:{purpose}'.encode()).hexdigest(),16) % len(_locks)
    with _locks[key]:
        # An explicit cache-only probe may inspect local observations. A
        # current review that requests an online refresh still uses adapters.
        local = None if purpose == 'current_review' and allow_fetch else _local(
            code, start, end, purpose, required_adjustment_mode,
            as_of=as_of if as_of is not None else end,
            observation_cutoff_at=observation_cutoff_at,
        )
        if local is None:
            if not allow_fetch:
                expected, calendar_known = ohlcv_fetch._daily_calendar_days(start,end)
                basis_label = '已核验前复权' if required_adjustment_mode == 'qfq' else '匹配口径'
                reason = (f'本地缺少{basis_label}观测或规范缓存' if calendar_known
                          else '交易日历未覆盖请求区间或存在日历冲突')
                raise ohlcv_fetch.DailyRangeUnavailableError(reason)
            from data_store.daily_source_preferences import load_daily_priority
            qfq_sources = {'tencent', 'eastmoney', 'efinance', 'baostock', 'tushare'}
            configured_source_order = (
                load_daily_priority() if source_order is None else tuple(source_order)
            )
            unsupported_sources = [
                str(source) for source in configured_source_order
                if str(source) not in FETCH_SOURCES
            ]
            if unsupported_sources:
                raise ValueError(
                    'unsupported daily OHLCV source(s): '
                    + ', '.join(unsupported_sources)
                )
            source_order = tuple(
                source for source in configured_source_order
                if source in FETCH_SOURCES
                and (required_adjustment_mode != 'qfq' or source in qfq_sources)
            )
            if required_adjustment_mode == 'qfq' and not source_order:
                raise ohlcv_fetch.DailyRangeUnavailableError('没有可用的前复权行情适配器')
            frame, metadata = ohlcv_fetch.ensure_daily_with_meta(code,start,end,purpose=purpose,
                total_timeout_seconds=total_timeout_seconds,source_order=source_order)
            # Promote only the exact persisted raw observations, never infer a
            # price basis from a DataFrame or from matching displayed prices.
            from data_store.connection import get_conn
            receipts=[]
            for batch_id in metadata.get('observation_batch_ids', []):
                row=get_conn().execute(
                    'SELECT source,adjustment_contract_json,received_at,provider_payload_json FROM ohlcv_observation_batch WHERE batch_id=? AND code=?',
                    (batch_id,code)).fetchone()
                if row:
                    contract=json.loads(row[1])
                    payload=json.loads(row[3])
                    rows=[{**item,'ts_code':code,'trade_date':str(item['timestamps'])[:10].replace('-',''),
                           'source_id':row[0],'adjustment_contract':contract,'provider_received_at':row[2]} for item in payload]
                    receipts.append(publish_eod_rows(rows))
            metadata['research_cache_publication']=receipts
            # Re-read the exact committed observation stream so current-review
            # callers receive the same verified adjustment and latest-bar evidence
            # that the database stores. Do not infer a basis from the DataFrame.
            if required_adjustment_mode == 'qfq' and metadata.get('observation_batch_ids'):
                persisted = _local(
                    code, start, end, purpose, required_adjustment_mode,
                    as_of=as_of if as_of is not None else end,
                    observation_cutoff_at=observation_cutoff_at,
                )
                if persisted:
                    persisted_frame, expected, persisted_contract, status_coverage = persisted
                    latest_observation = persisted_contract.get('_latest_bar_observation') or {}
                    persisted_batch_ids = {str(item) for item in metadata.get('observation_batch_ids', [])}
                    frame_days = set(pd.to_datetime(frame['timestamps'], errors='coerce').dt.strftime('%Y%m%d'))
                    latest_day = max(frame_days) if frame_days else None
                    contract_is_qfq = (
                        persisted_contract.get('adjustment_mode') == 'qfq'
                        and persisted_contract.get('basis_reference_status') == 'known'
                    )
                    if (
                        contract_is_qfq
                        and str(latest_observation.get('batch_id') or '') in persisted_batch_ids
                        and str(latest_observation.get('trade_date') or '').replace('-', '') == latest_day
                        and latest_day is not None
                        and float(latest_observation.get('close') or 0) == float(frame.iloc[-1]['close'])
                    ):
                        metadata['adjustment_contract'] = persisted_contract
                        metadata.update(status_coverage)
                        expected_days = [str(day).replace('-', '')[:8] for day in expected]
                        suspended_days = {
                            str(day).replace('-', '')[:8]
                            for day in status_coverage.get('suspended_sessions', [])
                        }
                        conflict_days = [
                            str(day).replace('-', '')[:8]
                            for day in status_coverage.get('status_conflict_sessions', [])
                        ]
                        expected_open_days = [day for day in expected_days if day not in suspended_days]
                        observed_days = set(expected_open_days) & frame_days
                        missing_days = [day for day in expected_open_days if day not in frame_days]
                        calendar_known = bool(expected_days)
                        missing_latest = bool(expected_open_days and expected_open_days[-1] not in frame_days)
                        metadata.update({
                            'calendar_coverage_known': calendar_known,
                            'expected_session_count': len(expected_open_days) if calendar_known else None,
                            'observed_session_count': len(observed_days) if calendar_known else None,
                            'missing_session_count': len(missing_days) if calendar_known else None,
                            'missing_sessions': missing_days if calendar_known else [],
                            'coverage_ratio': (len(observed_days) / len(expected_open_days)) if expected_open_days else None,
                            'coverage_status': (
                                'complete' if calendar_known and not missing_days and not conflict_days
                                else 'partial' if calendar_known else 'unknown'
                            ),
                            'data_as_of': str(frame['timestamps'].max()) if not frame.empty else None,
                            'data_stale': missing_latest,
                            'missing_session_interpretation': (
                                'unverified_missing_open_sessions_not_assumed_suspensions'
                                if missing_days or conflict_days else 'all_expected_sessions_observed_or_confirmed_suspended'
                            ),
                        })
                        metadata['coverage'] = {
                            **(metadata.get('coverage') or {}),
                            'expected_session_count': metadata['expected_session_count'],
                            'observed_session_count': metadata['observed_session_count'],
                            'coverage_complete': metadata['coverage_status'] == 'complete',
                        }
            metadata["supplemental_fields"] = _supplement_missing_amount(
                frame, code, purpose=purpose, cutoff_at=supplement_cutoff,
                price_contract=metadata.get("adjustment_contract"),
            )
            frame.attrs['market_data']=metadata
            return frame,metadata
        frame, expected, contract, status_coverage = local
        days = set(pd.to_datetime(frame['timestamps']).dt.strftime('%Y%m%d')) if not frame.empty else set()
        missing = [d for d in expected if d not in days]
        if missing and allow_partial:
            observed_count = len(set(expected) & days)
            metadata = {
                'source': contract.get('source'), 'purpose': purpose,
                'cache_status': 'partial_hit', 'fetched_ranges': [],
                'unresolved_ranges': [missing], 'coverage_status': 'partial',
                'expected_session_count': len(expected),
                'observed_session_count': observed_count,
                'missing_session_count': len(missing),
                'missing_sessions': missing,
                'coverage_ratio': observed_count / len(expected) if expected else None,
                'data_as_of': str(frame['timestamps'].max()) if not frame.empty else None,
                'data_stale': bool(expected and expected[-1] not in days),
                'adjustment_contract': contract, 'online_observed': False,
                'observation_cutoff_at': frozen_cutoff.isoformat() if frozen_cutoff else None,
                'freshness_policy': 'completed_session_calendar',
                'calendar_coverage_known': True,
                'missing_session_interpretation': 'unverified_missing_open_sessions_not_assumed_suspensions',
                **status_coverage,
            }
            frame = frame.reset_index(drop=True)
            frame.attrs['market_data'] = metadata
            return frame, metadata
        fetched = []
        fetched_frames = []
        deadline = time.monotonic() + total_timeout_seconds
        # Contiguous missing exchange sessions share a single range request.
        runs=[]
        for day in expected:
            if day not in missing: continue
            if runs and expected.index(day) == expected.index(runs[-1][-1])+1: runs[-1].append(day)
            else: runs.append([day])
        if runs and not allow_fetch:
            raise ohlcv_fetch.DailyRangeUnavailableError('缓存区间不完整，缺失交易日:'+','.join(missing))
        for run in runs:
            data, provenance = fetch_source_daily(code,run[0],run[-1],purpose=purpose,deadline_at=deadline,source_order=(contract['source'],))
            if data is None or data.empty: continue
            old_contract,old_status=data_coverage_repo._normalise_contract(contract['source'],contract)
            new_contract,new_status=data_coverage_repo._normalise_contract(provenance['source'],provenance['adjustment_contract'])
            basis_unknown = old_status != 'known' or new_status != 'known'
            if old_contract != new_contract or (basis_unknown and purpose != 'current_review'):
                raise ohlcv_fetch.DailyRangeUnavailableError('补取来源/复权契约与缓存不一致，未混入缓存')
            data_coverage_repo.record_observation_and_merge(code=code,frequency='1d',
                source=provenance['source'],adjustment_contract=provenance['adjustment_contract'],
                requested_start=run[0],requested_end=run[-1],received_at=provenance.get('received_at'),frame=data,
                merge_canonical=contract.get('_cache_storage')!='immutable_observation')
            fetched.append([run[0],run[-1]])
            fetched_frames.append(data.copy())
        if fetched_frames:
            # The write above is committed before this point. Reopening the shared
            # SQLite database only to verify our own committed rows creates an
            # avoidable lock race with the EOD collector and quote-cache writers.
            # Build this request's coherent result from the already validated
            # cache snapshot plus the exact same-contract provider rows we saved.
            frame = pd.concat([frame, *fetched_frames], ignore_index=True)
            frame = frame.drop_duplicates('timestamps', keep='last').sort_values('timestamps').reset_index(drop=True)
            frame = _validated_local_frame(frame, start, end)
        elif runs:
            # No provider rows were saved. A concurrent collector may still have
            # filled the gap while requests were in flight, so check once.
            frame, expected, contract, status_coverage = _local(
                code,start,end,purpose,required_adjustment_mode
            )
        days = set(pd.to_datetime(frame['timestamps']).dt.strftime('%Y%m%d')) if not frame.empty else set()
        missing = [d for d in expected if d not in days]
        if frame.empty or missing:
            raise ohlcv_fetch.DailyRangeUnavailableError('日线缺口未补齐:'+','.join(missing))
        metadata={'source':contract['source'],'purpose':purpose,'cache_status':'gaps_filled' if fetched else 'hit',
                  'fetched_ranges':fetched,'unresolved_ranges':[], 'coverage_status':'complete',
                  'expected_session_count':len(expected),'observed_session_count':len(expected),
                  'missing_session_count':0,'missing_sessions':[],'coverage_ratio':1.0,
                  'data_as_of':str(frame['timestamps'].max()),'data_stale':False,
                  'adjustment_contract':contract,'online_observed':bool(fetched),
                  'observation_cutoff_at': frozen_cutoff.isoformat() if frozen_cutoff else None,
                  'freshness_policy':'completed_session_calendar','calendar_coverage_known':True,
                  **status_coverage}
        frame=frame.reset_index(drop=True)
        metadata["supplemental_fields"] = _supplement_missing_amount(
            frame, code, purpose=purpose, cutoff_at=supplement_cutoff,
            price_contract=contract,
        )
        frame.attrs['market_data']=metadata
        return frame,metadata


def publish_eod_rows(rows, *, merge_canonical=True):
    """Publish raw EOD rows into the same provenance-aware research cache.

    A conflicting legacy price basis is reported, never overwritten.
    """
    import hashlib
    from data_store import data_coverage_repo
    from data_store.connection import get_conn
    from data_store.source_rights_gate import require_source_rights
    result = {'written_rows': 0, 'canonical_rows_written': 0,
              'raw_only_rows_written': 0, 'duplicates_skipped': 0,
              'conflicts': [], 'blocked_basis_unknown': [], 'errors': [],
              'canonical_merge_enabled': bool(merge_canonical)}
    conn = get_conn()
    data_coverage_repo._ensure_tables(conn)
    for row in rows:
        code=str(row['ts_code']).split('.')[0]
        contract=row.get('adjustment_contract') or {}
        if (row.get('source_id') not in ALL_SOURCES or contract.get('adjustment_mode')!='raw'
                or contract.get('basis_reference_status')!='known' or contract.get('basis_reference')!='unadjusted'):
            continue
        try:
            purpose = str(row.get('acquisition_purpose') or 'current_review')
            require_source_rights(_rights_source(row['source_id']),'ohlcv',purpose,frequency='1d')
            frame = pd.DataFrame([row])
            normalized_contract, _ = data_coverage_repo._normalise_contract(
                row['source_id'], contract,
            )
            contract_id = hashlib.sha256(
                data_coverage_repo._canonical_json(normalized_contract).encode('utf-8')
            ).hexdigest()
            payload_hash = data_coverage_repo.payload_sha256(frame)
            duplicate = conn.execute(
                '''SELECT 1 FROM ohlcv_observation_batch
                   WHERE code=? AND frequency='1d' AND source=?
                     AND adjustment_contract_id=? AND payload_sha256=?
                     AND fetch_status='success' LIMIT 1''',
                (code, row['source_id'], contract_id, payload_hash),
            ).fetchone()
            if duplicate:
                result['duplicates_skipped'] += 1
                continue
            data_coverage_repo.record_observation_and_merge(code=code, frequency='1d',source=row['source_id'],
                adjustment_contract=contract,requested_start=row['trade_date'],requested_end=row['trade_date'],
                received_at=row.get('provider_received_at'),frame=frame,
                merge_canonical=merge_canonical)
            result['written_rows'] += 1
            result['canonical_rows_written' if merge_canonical else 'raw_only_rows_written'] += 1
        except data_coverage_repo.AdjustmentBasisConflictError as exc:
            # The immutable observation has already committed. This status
            # describes why it could not merge with the canonical series.
            if exc.status == 'blocked_basis_unknown':
                result['blocked_basis_unknown'].append(code)
            else:
                result['conflicts'].append(code)
        except Exception as exc:
            result['errors'].append({'code':code,'error_type':type(exc).__name__})
    return result
