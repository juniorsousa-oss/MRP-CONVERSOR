import unittest
from unittest.mock import patch

import pipeline_sync as pipelines


class SingleFlightTests(unittest.TestCase):
    report = "Relatório Geral"

    def test_busy_report_does_not_run_second_conversion_even_if_forced(self):
        state = {"ready": True, "stale": True, "derived": {"available": True}}
        with pipelines._SYNC_LOCKS[self.report]:
            with patch.object(pipelines, "get_state", return_value=state), patch.object(
                pipelines, "_sync_pipeline_locked"
            ) as convert:
                result = pipelines.sync_pipeline(self.report, force=True)
                self.assertEqual(result["sync_status"], "PROCESSANDO")
                self.assertTrue(result["derived"]["available"])
                convert.assert_not_called()

    def test_lock_released_on_exception(self):
        with patch.object(pipelines, "_sync_pipeline_locked", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                pipelines.sync_pipeline(self.report)
        with patch.object(
            pipelines, "_sync_pipeline_locked", return_value={"sync_status": "ATUALIZADO"}
        ) as convert:
            self.assertEqual(pipelines.sync_pipeline(self.report)["sync_status"], "ATUALIZADO")
            convert.assert_called_once_with(self.report, False)
