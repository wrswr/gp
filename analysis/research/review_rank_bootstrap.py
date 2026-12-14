"""Compare frozen top-ten rankings with a paired moving-block bootstrap.

Input JSON keys: sessions, horizon (3 or 5), rows. Each row has trade_date,
code, baseline_score, candidate_score and realized_return_pct (null until mature).
The caller supplies a frozen universe with scores captured before outcomes.
Run: python -m analysis.research.review_rank_bootstrap input.json
"""
import argparse
import json
from pathlib import Path

import numpy as np


def compare_rankings(rows, sessions, horizon, *, block_days=10, seed=42, replicates=2000):
    if horizon not in (3, 5) or block_days < horizon or replicates < 1:
        raise ValueError("invalid horizon, block length or replicate count")
    if sessions != sorted(set(sessions)):
        raise ValueError("sessions must be unique and sorted")
    index = {day: i for i, day in enumerate(sessions)}
    by_date = {}
    for row in rows:
        day, code = row["trade_date"], row["code"]
        if day not in index or code in by_date.setdefault(day, {}):
            raise ValueError("unknown session or duplicate stock-date")
        by_date[day][code] = row

    daily = {}
    skipped = {}
    for day in sessions:
        pool = list(by_date.get(day, {}).values())
        fields = ("baseline_score", "candidate_score")
        if not pool or any(not isinstance(r.get(f), (int, float)) or
                           not np.isfinite(r[f]) for r in pool for f in fields):
            skipped[day] = "paired_scores_missing"
            continue
        selections = [sorted(pool, key=lambda r: (-r[f], r["code"]))[:10] for f in fields]
        # Rank before inspecting outcomes, so missing labels cannot change membership.
        values = [[r.get("realized_return_pct") for r in selection] for selection in selections]
        if any(not isinstance(v, (int, float)) or not np.isfinite(v) for side in values for v in side):
            skipped[day] = "selected_outcome_missing"
            continue
        first, second = (set(r["code"] for r in selection) for selection in selections)
        daily[day] = {
            "selected_n": len(first), "pool_n": len(pool),
            "changed_n": len(second - first),
            "baseline_mean": float(np.mean(values[0])), "candidate_mean": float(np.mean(values[1])),
            "mean_delta": float(np.mean(values[1]) - np.mean(values[0])),
            "downside_delta": float(np.mean(np.minimum(values[1], 0)) - np.mean(np.minimum(values[0], 0))),
        }
    fields = ("mean_delta", "downside_delta")
    blocks = [sessions[i:i + block_days] for i in range(len(sessions) - block_days + 1)]
    blocks = [block for block in blocks if all(day in daily for day in block)]
    result = dict(status="insufficient_data", horizon=horizon, block_days=block_days,
                  seed=seed, replicates=replicates, daily=daily, skipped=skipped)
    if len(daily) < 3 * block_days or not blocks:
        return result
    covered = sorted({day for block in blocks for day in block})
    if len(covered) < 3 * block_days:
        return result
    matrix = np.asarray([[[daily[day][f] for f in fields] for day in block] for block in blocks])
    rng = np.random.default_rng(seed)
    draws = []
    for _ in range(replicates):
        picked = rng.integers(len(blocks), size=(len(covered) + block_days - 1) // block_days)
        draws.append(matrix[picked].reshape(-1, len(fields))[:len(covered)].mean(axis=0))
    return dict(result, status="exploratory", bootstrap_dates=covered, metrics={
        f: {"observed_mean": float(np.mean([daily[day][f] for day in covered])),
            "resampling_p025_p975": np.quantile(np.asarray(draws)[:, i], [.025, .975]).tolist()}
        for i, f in enumerate(fields)
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--block-days", type=int, default=10)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    payload = json.loads(args.input.read_text(encoding="utf-8-sig"))
    print(json.dumps(compare_rankings(payload["rows"], payload["sessions"], payload["horizon"],
                                      block_days=args.block_days, seed=args.seed), ensure_ascii=False, indent=2))
