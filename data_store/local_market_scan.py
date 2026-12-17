"""Read-only screening boundary. Quotes and identities require independent snapshots.

Neither the selected-stock EOD manifest nor mutable market_daily certifies a
market-wide quote batch. No acquisition is performed here.
"""
from __future__ import annotations

import datetime as dt
import math
import json
import sqlite3
import zlib
import re

from data_store.eod_snapshot import sha256_json


def _instant(value):
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo and parsed.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _read(day, cutoff_at, kind):
    from data_store.connection import readonly_conn
    missing = dict(status="not_collected", reason_code="independent_local_" + kind + "_not_published")
    cutoff = _instant(cutoff_at)
    if not cutoff:
        return missing
    try:
        with readonly_conn() as db:
            if db is None or not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_scan_freezes'").fetchone():
                return missing
            field = "quote_blob" if kind == "market_wide_snapshot" else "roster_blob"
            row = db.execute(
                f"SELECT frozen_at, {field}, pair_id FROM market_scan_freezes "
                "WHERE trade_date=? AND frozen_at<=? ORDER BY frozen_at DESC LIMIT 1",
                (day, cutoff.isoformat(timespec="microseconds"))).fetchone()
        if row is None:
            return missing
        doc = json.loads(zlib.decompress(row[1]))
        if doc["frozen_at"] != row[0]:
            raise ValueError("freeze_time_mismatch")
        return dict(doc, pair_id=row[2])
    except (sqlite3.Error, ValueError, TypeError, KeyError, zlib.error):
        return dict(status="source_error", reason_code="local_market_scan_read_failed")


def read_local_market_wide_quotes(day, cutoff_at):
    return _read(day, cutoff_at, "market_wide_snapshot")


def read_local_target_roster(day, cutoff_at):
    return _read(day, cutoff_at, "target_roster")


def quote_snapshot_identity(manifest):
    """Proposed immutable quote manifest identity; the row hash binds all rows."""
    keys = ('schema_version', 'scope', 'session_status', 'trade_date', 'source_id', 'source_contract_id',
            'permission_status', 'received_at', 'frozen_at', 'rows_sha256')
    return sha256_json({key: manifest.get(key) for key in keys})


def roster_snapshot_identity(manifest):
    """Proposed identity of a separately verified target-date roster."""
    keys = ('trade_date', 'source', 'source_version', 'evidence_kind', 'evidence_sha256',
            'received_at', 'frozen_at', 'roster_sha256', 'identity_snapshot_id')
    return sha256_json({key: manifest.get(key) for key in keys})


def read_local_market_scan_snapshot(day, cutoff_at):
    day_key = str(day or '').replace('-', '')
    cutoff = _instant(cutoff_at)
    result = {'stocks': [], 'source': None, 'trade_date': day_key, 'error': None,
              'universe_coverage': None, 'quote_status': 'not_checked', 'row_validation': {'unique_rows': 0}}

    def blocked(reason):
        return {**result, 'error': reason}

    try:
        dt.datetime.strptime(day_key, '%Y%m%d')
    except ValueError:
        return blocked('invalid_target_day_or_cutoff')
    if len(day_key) != 8 or cutoff is None:
        return blocked('invalid_target_day_or_cutoff')

    quotes = read_local_market_wide_quotes(day_key, cutoff.isoformat())
    roster = read_local_target_roster(day_key, cutoff.isoformat())
    if roster.get('pair_id') and sha256_json(roster.get('evidence')) != roster.get('evidence_sha256'):
        return blocked('local_roster_evidence_mismatch')
    if quotes.get('pair_id') and (quotes['pair_id'] != roster.get('pair_id')
            or quotes['pair_id'] != sha256_json([quotes.get('snapshot_id'), roster.get('snapshot_id')])):
        return blocked('local_market_snapshot_pair_mismatch')
    return _validate_snapshot(day_key, cutoff, quotes, roster, result)


def _validate_snapshot(day_key, cutoff, quotes, roster, result):
    def blocked(reason):
        return {**result, 'error': reason}

    result['quote_status'] = quotes.get('status') or 'unknown'
    result['universe_coverage'] = roster
    if quotes.get('status') != 'ready':
        return blocked(quotes.get('reason_code') or 'local_market_wide_snapshot_unavailable')
    frozen = _instant(quotes.get('frozen_at'))
    received = _instant(quotes.get('received_at'))
    rows = quotes.get('rows')
    contract_id = str(quotes.get('source_contract_id') or '').strip()
    if (quotes.get('schema_version') != 'market-wide-raw-snapshot-v1'
            or quotes.get('scope') != 'shenzhen_shanghai_mainboard_traded'
            or quotes.get('session_status') != 'completed'
            or str(quotes.get('trade_date') or '').replace('-', '') != day_key
            or quotes.get('permission_status') != 'verified'
            or not quotes.get('source_id') or contract_id.lower() in ('', 'unknown', 'unverified')
            or not frozen or not received or not received <= frozen <= cutoff
            or not isinstance(rows, list) or sha256_json(rows) != quotes.get('rows_sha256')
            or quote_snapshot_identity(quotes) != quotes.get('snapshot_id')):
        return blocked('local_market_wide_snapshot_contract_invalid')

    if roster.get('status') == 'ready':
        roster_received, roster_frozen = _instant(roster.get('received_at')), _instant(roster.get('frozen_at'))
        if (not roster_received or not roster_frozen or not roster_received <= roster_frozen <= frozen
                or str(roster.get('trade_date') or '').replace('-', '') != day_key
                or roster.get('evidence_kind') not in {'independent_exchange_roster', 'independent_security_master'}
                or not roster.get('source') or not roster.get('source_version')
                or not re.fullmatch(r'[0-9a-fA-F]{64}', str(roster.get('identity_snapshot_id') or ''))
                or not isinstance(roster.get('expected_roster'), list)
                or sha256_json(roster['expected_roster']) != roster.get('roster_sha256')
                or not re.fullmatch(r'[0-9a-fA-F]{64}', str(roster.get('evidence_sha256') or ''))
                or roster_snapshot_identity(roster) != roster.get('snapshot_id')):
            roster = {'status': 'source_incomplete', 'reason_code': 'local_roster_date_time_or_independence_invalid'}
        result['universe_coverage'] = roster

    output, seen = [], set()
    for item in rows:
        if not isinstance(item, dict):
            return blocked('local_snapshot_invalid_row')
        match = re.fullmatch(r'(\d{6})\.(SH|SZ)', str(item.get('ts_code') or '').upper())
        observed = _instant(item.get('provider_received_at'))
        basis = item.get('adjustment_contract')
        if (not match or (match.group(1).startswith('6') and match.group(2) != 'SH')
                or (match.group(1).startswith(('0', '3')) and match.group(2) != 'SZ')
                or match.group(1) in seen or str(item.get('trade_date') or '').replace('-', '') != day_key
                or item.get('source_id') != quotes.get('source_id')
                or item.get('source_contract_id') != contract_id
                or not observed or observed > received or not isinstance(basis, dict)
                or basis.get('adjustment_mode') != 'raw' or basis.get('basis_reference_status') != 'known'
                or basis.get('basis_reference') != 'unadjusted'):
            return blocked('local_snapshot_row_contract_date_or_receipt_invalid')
        try:
            o, h, l, c = (float(item[key]) for key in ('open', 'high', 'low', 'close'))
            change = float(item['pct_chg'])
            if (not math.isfinite(change) or not all(math.isfinite(v) and v > 0 for v in (o, h, l, c))
                    or not l <= min(o, c) <= max(o, c) <= h):
                raise ValueError('invalid_ohlc')
        except (KeyError, TypeError, ValueError, OverflowError):
            return blocked('local_snapshot_invalid_ohlc')
        seen.add(match.group(1))
        output.append({'code': match.group(1), 'trade_date': day_key, 'price': c,
                       'change_pct': change, 'source': quotes['source_id']})
    if roster.get('status') == 'ready':
        names = {str(row.get('ts_code') or row.get('code') or '').split('.')[0]: row.get('name')
                 for row in roster['expected_roster'] if isinstance(row, dict)}
        for row in output:
            row['name'] = names.get(row['code']) or ''
    return {**result, 'stocks': output, 'source': quotes['source_id'], 'snapshot_id': quotes['snapshot_id'],
            'roster_snapshot_id': roster.get('snapshot_id'), 'identity_snapshot_id': roster.get('identity_snapshot_id'),
            'observation_cutoff_at': frozen.isoformat(),
            'row_validation': {'unique_rows': len(output), 'received_rows': len(output)}}


def publish_market_scan(day, batch):
    """Freeze a paired, self-contained scan in the same SQLite as EOD observations."""
    from zoneinfo import ZoneInfo
    from data_store.connection import get_conn
    from data_store.eod_snapshot import canonical_json
    from data_store.market_scan_master import fetch_traded_roster
    from data_store.official_calendar import latest_completed_session

    day = day.replace("-", "")
    now = dt.datetime.now(ZoneInfo("Asia/Shanghai"))
    if (now.strftime("%Y%m%d") != day or (latest_completed_session(now) or "").replace("-", "") != day
            or batch.get("status") != "success" or batch.get("permission_status") != "verified"):
        return dict(status="blocked", reason="market_batch_or_session_unverified")
    fields = ("ts_code", "trade_date", "open", "high", "low", "close", "pct_chg",
              "source_id", "source_contract_id", "provider_received_at", "adjustment_contract")
    rows = [{k: row.get(k) for k in fields} for row in batch["rows"]]
    if not rows:
        return dict(status="blocked", reason="empty_market_snapshot")
    stamps = [_instant(row["provider_received_at"]) for row in rows]
    if any(not t or t > now for t in stamps):
        return dict(status="blocked", reason="invalid_market_receipt")
    roster = fetch_traded_roster(day, {row["ts_code"] for row in rows})
    stamp = dt.datetime.now(dt.timezone.utc)
    frozen = stamp.isoformat(timespec="microseconds")
    roster["frozen_at"] = frozen
    roster["snapshot_id"] = roster_snapshot_identity(roster)
    quotes = dict(status="ready", schema_version="market-wide-raw-snapshot-v1",
                  scope="shenzhen_shanghai_mainboard_traded", session_status="completed",
                  source_id=batch["source_id"], source_contract_id=batch["source_contract_id"],
                  trade_date=day, permission_status=batch["permission_status"], frozen_at=frozen,
                  received_at=max(stamps).isoformat(), rows=rows, rows_sha256=sha256_json(rows))
    quotes["snapshot_id"] = quote_snapshot_identity(quotes)
    checked = _validate_snapshot(day, stamp, quotes, roster, {"error": None})
    if checked["error"] or checked["universe_coverage"].get("status") != "ready":
        return dict(status="blocked", reason=checked["error"] or "invalid_roster")
    expected = {r["ts_code"] for r in roster["expected_roster"]}
    actual = {r["ts_code"] for r in rows}
    pair = sha256_json([quotes["snapshot_id"], roster["snapshot_id"]])
    db = get_conn()
    db.execute("""CREATE TABLE IF NOT EXISTS market_scan_freezes(
        trade_date TEXT NOT NULL, frozen_at TEXT NOT NULL, pair_id TEXT UNIQUE NOT NULL,
        quote_blob BLOB NOT NULL, roster_blob BLOB NOT NULL, PRIMARY KEY(trade_date, frozen_at))""")
    db.execute("INSERT INTO market_scan_freezes VALUES(?,?,?,?,?)",
               (day, frozen, pair, zlib.compress(canonical_json(quotes).encode()),
                zlib.compress(canonical_json(roster).encode())))
    return dict(status="published" if expected == actual else "coverage_mismatch",
                pair_id=pair, trade_date=day, frozen_at=frozen, quotes=len(actual),
                expected=len(expected), missing=sorted(expected-actual), unexpected=sorted(actual-expected))
