import json
import tempfile
import unittest
from pathlib import Path

from webui.services import prediction_history_service as history_module


class PredictionHistoryMemoryTests(unittest.TestCase):
    def test_save_streams_existing_history_without_copying_the_full_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "prediction_history.json"
            path.write_text(
                json.dumps(
                    [
                        {"id": "old-1", "job_id": "job-1", "created_at": "2026-01-01", "result": {"stocks": []}},
                        {"id": "old-2", "job_id": "job-2", "created_at": "2026-01-02", "result": {"stocks": []}},
                    ]
                ),
                encoding="utf-8",
            )
            service = history_module.PredictionHistoryService(path, limit=3)

            deepcopy_calls = []
            original_deepcopy = history_module.copy.deepcopy
            original_dumps = history_module.json.dumps

            def track_deepcopy(value):
                deepcopy_calls.append(value)
                return original_deepcopy(value)

            def reject_full_json_dump(*_args, **_kwargs):
                raise AssertionError("history writes must stream JSON chunks")

            history_module.copy.deepcopy = track_deepcopy
            history_module.json.dumps = reject_full_json_dump
            try:
                saved = service.save(
                    job_id="job-new",
                    result={"stocks": [{"code": "600596", "admission": {"eligible": False}}]},
                    created_at="2026-01-03",
                )
            finally:
                history_module.copy.deepcopy = original_deepcopy
                history_module.json.dumps = original_dumps

            self.assertEqual(
                [record["id"] for record in json.loads(path.read_text(encoding="utf-8"))],
                [saved["id"], "old-1", "old-2"],
            )
            self.assertEqual(len(deepcopy_calls), 1)
            self.assertIsInstance(deepcopy_calls[0], dict)
            self.assertEqual(deepcopy_calls[0]["job_id"], "job-new")
            self.assertIsNotNone(service._cache_records)
            self.assertEqual(service._cache_records[0]["id"], saved["id"])

    def test_rate_and_remove_keep_history_cache_consistent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "prediction_history.json"
            service = history_module.PredictionHistoryService(path, limit=3)
            saved = service.save(job_id="job-1", result={"stocks": []}, created_at="2026-01-01")

            rated = service.rate(saved["id"], 2, "复核")
            self.assertIsNotNone(rated)
            self.assertEqual(rated["feedback"]["score"], 2)
            self.assertEqual(service.get(saved["id"])["feedback"]["note"], "复核")
            self.assertTrue(service.remove(saved["id"]))
            self.assertIsNone(service.get(saved["id"]))


if __name__ == "__main__":
    unittest.main()
