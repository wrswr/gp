from __future__ import annotations

import csv
import hashlib
import json
import math
import unittest
from pathlib import Path

from scripts.research_c6_f4_verify_public_data import verify

FIXTURE = Path(__file__).parent / "fixtures" / "c6_f3_public_cc0"


class PublicMarketSampleTests(unittest.TestCase):
    def test_intake_manifest_verifies_complete_file_and_tree(self) -> None:
        manifest = FIXTURE / "intake_manifest.json"
        receipt = verify(FIXTURE / "data", manifest)
        self.assertEqual(receipt["status"], "verified")
        self.assertEqual(receipt["file_count"], 1)
        self.assertEqual(receipt["total_bytes"], 4_820_733)
        self.assertEqual(receipt["tree_sha256"],
                         "465ed1bc903a541955f42ce7fb60370f03871bcf2239659b7d5d43016c9d77f5")

    def test_csv_is_read_streamingly_and_preserves_declared_sample_denominator(self) -> None:
        path = FIXTURE / "data" / "prices.csv"
        digest = hashlib.sha256()
        rows = 0
        symbols: set[str] = set()
        dates: set[str] = set()
        identities: set[tuple[str, str]] = set()
        with path.open("rb") as raw:
            for block in iter(lambda: raw.read(1 << 20), b""):
                digest.update(block)
        self.assertEqual(digest.hexdigest(),
                         "9c2c6d7ebe39b6971a761880e1b5efe5dca1e887d51d9f5afdd059d4c2ac9971")
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            self.assertEqual(set(reader.fieldnames or ()),
                             {"Date", "Symbol", "Adj Close", "Close", "High", "Low", "Open", "Volume"})
            for row in reader:
                symbol, session = row["Symbol"], row["Date"]
                self.assertTrue(symbol and session)
                self.assertNotIn((symbol, session), identities)
                identities.add((symbol, session))
                numeric = [float(row[key]) for key in ("Adj Close", "Close", "High", "Low", "Open", "Volume")]
                self.assertTrue(all(math.isfinite(value) for value in numeric))
                self.assertGreater(numeric[0], 0)
                self.assertGreater(numeric[1], 0)
                self.assertGreaterEqual(numeric[2], numeric[3])
                rows += 1
                symbols.add(symbol)
                dates.add(session)
        self.assertEqual((rows, len(symbols), len(dates)), (43_277, 172, 252))
        self.assertEqual((min(dates), max(dates)), ("2023-12-21", "2024-12-20"))

    def test_fixture_manifest_explicitly_refuses_pit_or_accuracy_claim(self) -> None:
        manifest = json.loads((FIXTURE / "intake_manifest.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(manifest["scope"], "test_fixture_only")
        limits = set(manifest["limitations"])
        self.assertIn("not a point-in-time constituent universe", limits)
        self.assertIn("not accepted as forecast-quality evidence", limits)


if __name__ == "__main__":
    unittest.main()
