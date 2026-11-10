from pathlib import Path

import pytest

from research.c6_f3_real_market_runner_20261105_v2 import (
    EXPECTED_DB_SHA256,
    EXPECTED_ROWS,
    EXPECTED_ROWS_SHA256,
    EXPECTED_SECURITIES,
    SOURCE_DB,
    WORKSPACE,
    validate_exploratory_bundle,
)


def test_versioned_runner_uses_frozen_20261104_database_path_and_hash():
    if not SOURCE_DB.is_file():
        pytest.skip('frozen 1GB sample DB is retained in the data archive and is not duplicated into the dev checkout')
    expected = WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104" / "ashare_pit.duckdb"
    assert SOURCE_DB == expected
    assert SOURCE_DB.is_file()
    result = validate_exploratory_bundle(verify_source_db=True)
    assert result["source_database_sha256"] == EXPECTED_DB_SHA256
    assert result["sample_sha256"] == EXPECTED_ROWS_SHA256
    assert result["row_count"] == EXPECTED_ROWS == 2200
    assert result["security_count"] == EXPECTED_SECURITIES == 100
    assert result["session_count"] == 22
    assert result["acceptance_status"] == "not_accepted"
    assert result["effect_status"] == "not_confirmed"
    assert result["docker_execution"] == "not_started_by_preflight"