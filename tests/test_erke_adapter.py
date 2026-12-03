"""验证鸿星尔克业务错误、重复签到及奖励回查，网络全部使用替身。"""
from datetime import datetime
from unittest import TestCase, main
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import erke_adapter as erke


def state(signed):
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    return {'memberSignCalendar': [{'year': now.year, 'month': now.month, 'day': now.day,
            'currentDayFlag': 1, 'signFlag': signed,
            'memberSignAwards': [{'type': 'integral', 'count': 10}]}]}


class ErkeTest(TestCase):
    def test_business_error_is_not_success(self):
        for raw in [{'code': '1001', 'message': '操作成功', 'result': []}, {'result': []}]:
            with self.assertRaises(erke.APIError):
                erke.unwrap(raw, True)

    def test_missing_balance_not_zero(self):
        with self.assertRaises(erke.APIError):
            erke.balance({'success': True, 'result': {'errcode': 0, 'response': {}}})

    def test_guest_rejected_before_network(self):
        with self.assertRaises(erke.APIError):
            erke.Client('unused.py', {'memberId': '-1'})

    def test_reward_confirmed(self):
        client = Mock()
        client.info.side_effect = [state(0), state(1)]
        client.points.side_effect = [0, 10]
        result = erke.run(client)
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertEqual(result['points_delta'], 10)
        client.sign.assert_called_once()

    def test_no_repeat_sign(self):
        client = Mock()
        client.info.side_effect = [state(1), state(1)]
        client.points.side_effect = [10, 10]
        self.assertEqual(erke.run(client)['status'], 'ALREADY')
        client.sign.assert_not_called()

    def test_receipt_without_points_is_partial(self):
        client = Mock()
        client.info.side_effect = [state(0), state(1)]
        client.points.side_effect = [0, 0]
        self.assertEqual(erke.run(client)['status'], 'PARTIAL')

    def test_points_without_signed_state_is_partial(self):
        client = Mock()
        client.info.side_effect = [state(0), state(0)]
        client.points.side_effect = [0, 10]
        self.assertEqual(erke.run(client)['status'], 'PARTIAL')

    def test_write_timeout_readback_can_confirm(self):
        client = Mock()
        client.info.side_effect = [state(0), state(1)]
        client.points.side_effect = [0, 10]
        client.sign.side_effect = erke.requests.Timeout()
        self.assertEqual(erke.run(client)['status'], 'COMPLETED')
        client.sign.assert_called_once()

    def test_transport_rejects_other_actions(self):
        with self.assertRaises(erke.APIError):
            erke.Transport().post(erke.BASE + '/update-member.json')


if __name__ == '__main__':
    main()
