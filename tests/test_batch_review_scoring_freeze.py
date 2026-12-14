"""Batch scoring must consume only inputs frozen before scoring starts."""

import webui.core as core


def test_batch_review_processor_disables_source_switch_during_scoring():
    captured = {}

    class Processor:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    params = {
        "max_concurrent": 3,
        "collection_timeout": 120,
        "scoring_timeout": 60,
    }

    core._build_batch_review_processor(Processor, params, "job-123")

    assert captured == {
        "max_concurrent": 3,
        "collection_timeout": 120,
        "scoring_timeout": 60,
        "enable_progress_bar": False,
        "allow_market_fetch": False,
        "scoring_run_id": "job-123",
    }
