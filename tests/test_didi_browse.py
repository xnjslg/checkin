"""核对浏览任务范围、领奖状态和未知写结果处理；真实页面另留运行回执。"""
import unittest
from unittest.mock import Mock
from didi_browse import TASKS, Runner, approved, decision


class BrowseTests(unittest.TestCase):
    def test_missing_private_location_stops_before_navigation(self):
        runner = object.__new__(Runner)
        runner.auth = {}
        runner.page = Mock()
        with self.assertRaisesRegex(RuntimeError, 'missing_city_id'):
            runner.home()
        runner.page.goto.assert_not_called()
        for kind in TASKS:
            with self.assertRaisesRegex(RuntimeError, 'missing_browse_location'):
                runner.browse(kind)
        runner.page.wait_for_url.assert_not_called()

    def test_home_uses_configured_city(self):
        runner = object.__new__(Runner)
        runner.auth = {'location': {'cityId': 123}}
        runner.page = Mock()
        def loaded():
            runner.tasks, runner.balance = [{}], 0
        runner.page.goto.side_effect = lambda *a, **kw: loaded()
        runner.home()
        self.assertEqual(runner.page.goto.call_args.args[0],
                         'https://prod.didi.cn/welfare-center/index?city_id=123')

    def task(self, status="complete"):
        kind = next(iter(TASKS))
        return {"type": kind, "title": TASKS[kind], "max_amount": 2,
                "awards": [{"type": "ut_bonus", "value": 2}], "status": status}

    def test_purchase_task_is_excluded(self):
        task = self.task()
        task.update(type="purchase", title="完成一笔滴滴租车订单")
        self.assertFalse(approved(task))

    def test_changed_reward_needs_review(self):
        task = self.task()
        task["max_amount"] = 1200
        self.assertEqual(decision(task, None), "rules_changed")

    def test_enrolled_is_not_claimable(self):
        self.assertEqual(decision(self.task("ing"), None), "browse")
        self.assertEqual(decision(self.task(), None), "claim")

    def test_unknown_reward_is_not_replayed(self):
        self.assertEqual(decision(self.task(), "pending"), "previous_request_unconfirmed")

    def test_official_claimed_state_overrides_pending(self):
        self.assertEqual(decision(self.task("finish"), "pending"), "already")

    def test_unknown_state_is_not_success(self):
        self.assertEqual(decision(self.task("under_review"), None), "unavailable")

    def test_automatic_reward_is_verified_without_second_claim(self):
        runner = object.__new__(Runner)
        runner.journal = {}
        runner.key = lambda _: "test"
        runner.balance = 1
        task = self.task("ing")
        def home():
            runner.balance = 3 if runner.browse.called else 1
        runner.home = home
        runner.find = lambda _: {**task, "status": "finish" if runner.browse.called else "ing"}
        button = Mock()
        runner.button = lambda _: button
        runner.browse = Mock(return_value="/list")
        result = runner.task(task["type"], False)
        self.assertEqual(result["state"], "auto_claimed")
        self.assertEqual(result["reward"], 2)
        self.assertTrue(result["ok"])
        self.assertEqual(button.click.call_count, 1)  # 只有进入任务页的点击。


if __name__ == "__main__":
    unittest.main()
