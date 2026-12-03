"""离线验证顺丰任务范围、失败停止和积分到账判定。"""
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

import sf_adapter as sf


class FakeClient:
    device_id = 'test-device'

    def __init__(self, sign_ok=True, finish_ok=True, reward_ok=True, update=True, completed=False):
        self.last = {}
        self.sign_ok, self.finish_ok, self.reward_ok, self.update = sign_ok, finish_ok, reward_ok, update
        self.task = {'title': '浏览页面', 'taskPeriod': 'D', 'actionType': '07', 'status': 3 if completed else 2,
                     'point': 2, 'taskCode': 'code', 'taskId': 'id', 'strategyId': 'strategy'}
        self.points = 0
        self.calls = []

    def query(self, channel='1'):
        return {'success': True, 'obj': {'totalPoint': self.points, 'taskTitleLevels': [deepcopy(self.task)]}}

    def request(self, url, data=None, **kwargs):
        path = url.removeprefix(sf.BASE)
        self.calls.append(path)
        if path == sf.SIGN:
            value = {'success': self.sign_ok, 'obj': {'hasFinishSign': 1, 'countDay': 1}}
        elif path == sf.TODAY:
            value = {'success': True, 'obj': {'signed': True}}
        elif path == sf.FINISH:
            value = {'success': self.finish_ok}
        elif path == sf.REWARD:
            value = {'success': self.reward_ok}
            if self.reward_ok and self.update:
                self.task['status'] = 3
                self.points += 2
        else:
            raise AssertionError(path)
        self.last[path] = value
        return value


class SFTest(unittest.TestCase):
    def test_expired_user_info_stops_before_actions(self):
        client = FakeClient()
        with patch.object(sf, 'task_snapshot', return_value={
            'success': False, 'errorCode': '100111',
            'errorMessage': '用户信息失效，请退出重新进入',
        }):
            result = sf.run(None, client)
        self.assertEqual(result['status'], 'LOGIN')
        self.assertEqual(client.calls, [])

    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / '.runtime/sources/leaflow/SFSU_checkin.py'
        if not path.exists():
            raise unittest.SkipTest('fixed upstream not prepared')
        cls.upstream = sf.load_upstream(path)

    def run_fake(self, **kwargs):
        client = FakeClient(**kwargs)
        with patch.object(sf.time, 'sleep'):
            result = sf.run(self.upstream, client)
        return result, client

    def test_task_scope_excludes_follow_profile_shipping_and_spending(self):
        task = FakeClient().task
        self.assertTrue(sf.eligible(task))
        for change in ({'taskPeriod': 'T'}, {'actionType': '0107'}, {'title': '参与积分活动'},
                       {'title': '关注公众号'}, {'title': '设置顺丰ID'}, {'taskCode': ''}):
            self.assertFalse(sf.eligible(task | change))

    def test_real_upstream_functions_complete_and_verify_points(self):
        result, client = self.run_fake()
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertEqual(result['points_delta'], 2)
        self.assertEqual(client.calls, [sf.SIGN, sf.TODAY, sf.FINISH, sf.REWARD])

    def test_completed_task_is_not_replayed(self):
        result, client = self.run_fake(completed=True)
        self.assertEqual(result['status'], 'ALREADY')
        self.assertEqual(client.calls, [sf.SIGN, sf.TODAY])

    def test_sign_failure_stops_task_actions(self):
        result, client = self.run_fake(sign_ok=False)
        self.assertEqual(result['status'], 'FAILED')
        self.assertEqual(client.calls, [sf.SIGN])

    def test_finish_failure_does_not_claim_reward(self):
        result, client = self.run_fake(finish_ok=False)
        self.assertEqual(result['status'], 'PARTIAL')
        self.assertNotIn(sf.REWARD, client.calls)

    def test_request_success_without_updated_progress_is_partial(self):
        result, _ = self.run_fake(update=False)
        self.assertEqual(result['status'], 'PARTIAL')

    def test_claim_failure_is_partial(self):
        result, _ = self.run_fake(reward_ok=False)
        self.assertEqual(result['status'], 'PARTIAL')

    def test_coupon_orders_are_blocked_before_network(self):
        client = sf.Client({'cookies': [], 'device_id': 'test'})
        with self.assertRaises(ValueError):
            client.request(sf.BASE + sf.PREFIX + '~memberGoods~pointMallService~createOrder')

    def test_weekly_and_monthly_browsing_are_eligible(self):
        for period in ('W', 'M'):
            self.assertTrue(sf.eligible(FakeClient().task | {'taskPeriod': period}))

    def test_task_channels_deduplicate_same_task_id(self):
        client = FakeClient()
        self.assertEqual(len(sf.task_snapshot(client)['obj']['taskTitleLevels']), 1)

    def test_new_sign_requires_reread_signed_state(self):
        client = FakeClient()
        replies = [{'success': True, 'obj': {'signed': False}},
                   {'success': True, 'obj': {'signed': True, 'awardType': 'SFP', 'awardNum': 1}},
                   {'success': True, 'obj': {'signed': False}}]
        with patch.object(client, 'request', side_effect=replies):
            self.assertEqual(sf.sign_v2(client)['status'], 'FAILED')

    def test_new_sign_success_sanitizes_coupon_fields(self):
        client = FakeClient()
        replies = [{'success': True, 'obj': {'signed': False}},
                   {'success': True, 'obj': {'signed': True, 'awardType': 'SFP', 'awardNum': 1,
                    'award': {'productDTOList': [{'productName': '签到券', 'couponNo': 'private'}]}}},
                   {'success': True, 'obj': {'signed': True}}]
        with patch.object(client, 'request', side_effect=replies):
            result = sf.sign_v2(client)
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertEqual(result['points'], 1)
        self.assertNotIn('couponNo', result['rewards'][0])


if __name__ == '__main__':
    unittest.main()
