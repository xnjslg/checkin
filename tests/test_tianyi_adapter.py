"""验证天翼回执判定和固定上游任务链；HTTP 使用模拟响应，不触发真实签到。"""
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
import unittest

import tianyi_adapter as adapter


class TianyiTest(unittest.TestCase):
    def test_personal_sign_requires_explicit_flag_and_reward(self):
        for flag, status in ((False, 'COMPLETED'), ('false', 'COMPLETED'),
                             (True, 'ALREADY'), ('true', 'ALREADY')):
            self.assertEqual(adapter.sign_status({'isSign': flag, 'netdiskBonus': 50}), status)
        for value in ({}, {'errorCode': 'InvalidSessionKey'}, {'netdiskBonus': 50},
                      {'isSign': False, 'netdiskBonus': 0}, {'isSign': False, 'netdiskBonus': None}):
            self.assertEqual(adapter.sign_status(value), 'FAILED')

    def test_draw_requires_prize_or_explicit_no_chance(self):
        self.assertEqual(adapter.draw_status({'prizeName': '50M空间'}), 'COMPLETED')
        self.assertEqual(adapter.draw_status({'errorCode': 'User_Not_Chance'}), 'NO_CHANCE')
        for value in ({}, '<html>login</html>', {'errorCode': 'InvalidSessionKey', 'prizeName': 'x'}):
            self.assertEqual(adapter.draw_status(value), 'FAILED')

    def test_family_xml_requires_positive_amount_and_success(self):
        self.assertEqual(adapter.sign_status('<r><res_code>0</res_code><bonusSpace>100</bonusSpace></r>', True), 'COMPLETED')
        self.assertEqual(adapter.sign_status('<r><errorCode>InvalidAccessToken</errorCode></r>', True), 'FAILED')
        self.assertEqual(adapter.sign_status('<r><bonusSpace>100</bonusSpace></r>', True), 'FAILED')

    def test_real_upstream_stops_before_actions_when_logged_out(self):
        class Fake:
            events = []
            def request(self, message):
                self.events.append({'path': '/api/portal/v2/getUserBriefInfo.action', 'data': {'res_code': -1}})
                return {'res_code': -1}
        source = Path(__file__).resolve().parents[1] / '.runtime/sources/wps-sign/polymerization/tianyi.js'
        if not source.exists():
            self.skipTest('fixed upstream not prepared')
        fake = Fake()
        result = adapter.execute(source, fake)
        self.assertEqual(result['status'], 'LOGIN')
        self.assertEqual(len(fake.events), 1)

    def test_missing_actions_and_verification_are_partial(self):
        events = [{'path': '/mkt/userSign.action', 'data': {'isSign': False, 'netdiskBonus': 50}}]
        self.assertEqual(adapter.summarize(events, {'login': True})['status'], 'PARTIAL')

    def test_transport_rejects_unexpected_actions_before_network(self):
        transport = adapter.Transport({})
        for url in ('https://example.com/', 'https://cloud.189.cn/api/open/file/deleteFile.action',
                    'https://m.cloud.189.cn/v2/drawPrizeMarketDetails.action?taskId=BUY&activityId=ACT_SIGNIN'):
            with self.assertRaises(ValueError):
                transport.request({'url': url})

    def test_confirmed_reward_and_no_draw_chances_complete_without_family(self):
        now = int(datetime.now(ZoneInfo('Asia/Shanghai')).timestamp() * 1000)
        events = [
            {'path': '/listGrow.action', 'data': {'res_code': 0, 'space': {}}},
            {'path': '/userSign.action', 'data': {'isSign': False, 'netdiskBonus': 65}},
            *[{'path': '/drawPrizeMarketDetails.action', 'task': task,
               'data': {'errorCode': 'User_Not_Chance'}} for task in adapter.DRAW_TASKS],
            {'path': '/listGrow.action', 'data': {'growList': [
                {'taskName': '每日签到送空间', 'changeValue': 65, 'changeTime': now}]}},
        ]
        result = adapter.summarize(events, {'login': True, 'family_enabled': False})
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertTrue(result['personal_reward_verified'])
        events[-1]['data']['growList'][0]['changeValue'] = 64
        self.assertEqual(adapter.summarize(events, {'login': True, 'family_enabled': False})['status'], 'PARTIAL')


if __name__ == '__main__':
    unittest.main()
