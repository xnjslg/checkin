"""核对小米任务范围、登录失败保护、重复领奖及奖励回查。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock
import unittest

from xiaomi_adapter import Journal, Transport, free_task, run_mijin, run_youpin


class XiaomiTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.journal = Journal(Path(folder.name) / "state.json", "test-account")

    def youpin(self, signed=False):
        info = {"code": 0, "data": {"actInfo": {"status": 1}, "signUserInfo": {"sign": signed}}}
        return SimpleNamespace(ACT_ID="test", get_act_info=Mock(return_value=(200, info)),
                               user_balance=Mock(return_value=(200, {"code": 0, "data": {"totalAmount": 0}})),
                               click_sign=Mock())

    def test_invalid_login_never_signs(self):
        up = self.youpin()
        up.get_act_info.return_value = (200, {"code": 401})
        self.assertEqual(run_youpin(up, self.journal)[0], "LOGIN")
        up.click_sign.assert_not_called()

    def test_already_signed_never_replays(self):
        up = self.youpin(True)
        self.assertEqual(run_youpin(up, self.journal)[0], "ALREADY")
        up.click_sign.assert_not_called()

    def test_unknown_state_never_signs(self):
        up = self.youpin(None)
        self.assertEqual(run_youpin(up, self.journal)[0], "FAILED")
        up.click_sign.assert_not_called()

    def test_unknown_write_survives_restart(self):
        up = self.youpin()
        up.click_sign.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            run_youpin(up, self.journal)
        up.click_sign.reset_mock()
        restored = Journal(self.journal.file, "test-account")
        self.assertEqual(run_youpin(up, restored)[0], "FAILED")
        up.click_sign.assert_not_called()

    def test_success_needs_official_signed_state_and_balance(self):
        up = self.youpin()
        up.get_act_info.side_effect = [up.get_act_info.return_value, self.youpin(True).get_act_info.return_value]
        up.user_balance.side_effect = [(200, {"code": 0, "data": {"totalAmount": n}}) for n in (0, 25)]
        up.click_sign.return_value = (200, {"code": 0, "data": {"amount": "0.25"}})
        state, report = run_youpin(up, self.journal)
        self.assertEqual(state, "COMPLETED")
        self.assertEqual(report["balance_delta_fen"], 25)

    def test_paid_and_unknown_tasks_are_not_free(self):
        for kind, name in [(200, "购买后浏览"), (211, "浏览第三方App"), (128, "米金抽奖"), (110, "充值奖励")]:
            self.assertFalse(free_task({"type": kind, "taskName": name}))
        self.assertTrue(free_task({"type": 110, "taskName": "每日签到"}))
        self.assertTrue(free_task({"type": 200, "taskName": "查看专属会员权益",
                                  "taskSpecConfig": {"subType": 2, "duration": 10}}))
        self.assertFalse(free_task({"type": 200, "taskName": "浏览视频",
                                   "taskSpecConfig": {"subType": 5, "duration": 1, "outerDone": True}}))

    def test_missing_mijin_balance_does_not_start_tasks(self):
        up = SimpleNamespace(mi_coin=Mock(return_value=None), task_list=Mock())
        self.assertEqual(run_mijin(up, self.journal)[0], "FAILED")
        up.task_list.assert_not_called()

    def test_expired_task_keeps_reason_and_is_not_retried_today(self):
        up = SimpleNamespace(mi_coin=Mock(return_value=20),
                             task_list=Mock(return_value=([{"id": "old", "taskName": "米金签到", "type": 110}], "act")),
                             do_task=Mock(return_value=(None, 200006, "任务已结束")), done_task=Mock())
        _, first = run_mijin(up, self.journal)
        self.assertEqual(first["tasks"][0]["state"], "expired")
        _, second = run_mijin(up, self.journal)
        self.assertEqual(second["tasks"][0]["state"], "expired")
        self.assertEqual(up.do_task.call_count, 1)
        up.done_task.assert_not_called()

    def test_readonly_and_unapproved_hosts_are_blocked(self):
        io = Transport({"cookie": "test", "user_agent": "test"}, True)
        with self.assertRaises(ValueError):
            io.request("https://m.xiaomiyoupin.com", "/mtop/act/redPacketSign/clickSign", [])
        with self.assertRaises(ValueError):
            io.request("https://example.com", "/mtop/act/redPacketSign/getActInfo", [])


if __name__ == "__main__":
    unittest.main()
