"""验证京东额外任务的失败隔离、到账核验和不确定写请求不重放。"""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import jd_extra
import jd_farm_adapter


class ExtraTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.journal = jd_extra.Journal(Path(self.temp.name) / "state.json")

    def test_403_prevents_writes_and_later_queries_today(self):
        module = Mock()
        module.interact_api.return_value = (403, {})
        self.assertEqual(jd_extra.interact(module, self.journal)["state"], "blocked_403")
        reloaded = jd_extra.Journal(self.journal.path)
        self.assertEqual(jd_extra.interact(module, reloaded)["state"], "blocked_403_today")
        self.assertEqual(module.interact_api.call_count, 1)
        module.interact_do_task.assert_not_called()
        module.interact_draw.assert_not_called()

    def test_task_receipt_requires_completed_readback(self):
        module = Mock(AUTO_TASK_EXTRA_TYPES=("sign",))
        task = {"id": "task", "extraType": "sign", "completionFlag": False}
        module.interact_api.side_effect = [(200, {"success": True, "data": value}) for value in
            ({"usable": 0}, {"assignmentInfoList": [task]}, {"usable": 0},
             {"usable": 0}, {"assignmentInfoList": [task]})]
        module.interact_do_task.return_value = {"success": True, "code": "0"}
        self.assertEqual(jd_extra.interact(module, self.journal)["state"], "tasks_not_verified")

    def test_no_orders_only_queries(self):
        client = Mock()
        client.call.return_value = {"orderList": [], "balanceBeans": 16}
        result = jd_extra.shopping(client, self.journal)
        self.assertTrue(result["ok"])
        self.assertEqual(result["claimed_orders"], 0)
        client.call.assert_called_once_with("manualCollectIndex", {"rnClient": "1"})

    @patch("jd_extra.time.sleep")
    def test_order_receipt_without_balance_change_is_failure(self, sleep):
        client = Mock()
        client.call.side_effect = [{"orderList": [{"orderIdStr": "order"}], "balanceBeans": 16},
                                   {"collectStatus": "0000"}, {"orderList": [], "balanceBeans": 16}]
        result = jd_extra.shopping(client, self.journal)
        self.assertEqual(result["state"], "claim_not_verified")

    def test_unknown_claim_is_not_repeated_and_error_is_sanitized(self):
        client = Mock()
        before = {"orderList": [{"orderIdStr": "order"}], "balanceBeans": 16}
        client.call.side_effect = [before, RuntimeError("URL?cookie=private")]
        result = jd_extra.shopping(client, self.journal)
        self.assertEqual(result["state"], "RuntimeError")
        client.call.reset_mock(side_effect=True)
        client.call.return_value = before
        result = jd_extra.shopping(client, jd_extra.Journal(self.journal.path))
        self.assertEqual(result["state"], "previous_claim_needs_review")
        self.assertEqual(client.call.call_count, 1)


class FarmTests(unittest.TestCase):
    def module(self):
        module = Mock()
        module.get_home.return_value = (0, "", {"hasPlantSku": True, "bottleWater": 0})
        module.biz.side_effect = lambda raw: (raw.get("code"), "", {})
        module.claim_free_water.side_effect = lambda cfg: module.biz(
            module.call("farm", "water_pop_window", {}, cfg))[:2]
        return module

    def test_no_crop_prevents_writes(self):
        module = self.module()
        module.get_home.return_value = (0, "", {"hasPlantSku": False})
        state, result = jd_farm_adapter.run(module, {})
        self.assertEqual((state, result["reason"]), ("FAILED", "needs_crop_selection"))
        module.call.assert_not_called()

    def test_unknown_write_persists_pending_and_prevents_replay(self):
        module = self.module()
        module.call.return_value = {"_fail": "timeout"}
        cfg = {}
        state, result = jd_farm_adapter.run(module, cfg)
        self.assertEqual(result["reason"], "farm_request_unconfirmed")
        self.assertEqual(cfg["_pending_action"], "water_pop_window")
        original_count = module.call.call_count
        state, result = jd_farm_adapter.run(module, cfg)
        self.assertEqual(result["reason"], "previous_action_needs_review")
        self.assertEqual(module.call.call_count, original_count)

    def test_rate_limit_stops_tasks_and_watering(self):
        module = self.module()
        module.call.return_value = {"code": 405}
        state, result = jd_farm_adapter.run(module, {})
        self.assertEqual(result["reason"], "farm_rate_limited")
        module.call.assert_called_once_with("farm", "water_pop_window", {}, {}, retry=0)
        module.run_tasks.assert_not_called()
        module.run_water_loop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
