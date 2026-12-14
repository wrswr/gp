from webui.services.stock_scan_candidates import split_scan_candidates


def test_capped_initial_scan_does_not_drop_requested_or_screened_candidates():
    requested = [f'{code:06d}' for code in range(1, 151)]
    screened = [*requested[90:120], *[f'{code:06d}' for code in range(151, 181)]]

    initial, expansion = split_scan_candidates(requested, screened, initial_limit=100)

    assert len(initial) == 100
    assert len(set(initial + expansion)) == 180
    assert set(requested) <= set(initial + expansion)
    assert set(screened) <= set(initial + expansion)
    assert len(initial + expansion) == len(set(initial + expansion))


def test_scan_candidate_partition_preserves_first_occurrence_order():
    initial, expansion = split_scan_candidates(
        ['600460', '600460', '000650'],
        ['600460', '000650', '601012'],
        initial_limit=1,
    )

    assert initial == ['600460']
    assert expansion == ['000650', '601012']
