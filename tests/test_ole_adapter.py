"""验证 Ole 业务失败、重复签到及实际积分到账的判定。"""
import unittest
from unittest.mock import Mock
import ole_adapter as ole


class OleTest(unittest.TestCase):
    def client(self, initial='N', final='Y', before=6, after=11):
        c = Mock()
        c.state.side_effect = [{'sign_of_day': initial, 'succession_sign_day': 0,
                               'cycle_sign_messages': [{'integral': 5}]}] + [{'sign_of_day': final}] * 4
        c.points.side_effect = [before] + [after] * 4
        return c

    def test_points_and_state_required(self):
        self.assertEqual(ole.run(self.client())['points_delta'], 5)
        self.assertEqual(ole.run(self.client(after=6), lambda _: None)['status'], 'PARTIAL')
        self.assertEqual(ole.run(self.client(after=8), lambda _: None)['status'], 'PARTIAL')
        self.assertEqual(ole.run(self.client(final='N'), lambda _: None)['status'], 'PARTIAL')

    def test_repeat_does_not_write(self):
        c = self.client(initial='Y', before=11)
        self.assertEqual(ole.run(c)['status'], 'ALREADY')
        c.sign.assert_not_called()

    def test_error_does_not_retry_write(self):
        c = self.client(final='N', after=6)
        c.sign.side_effect = ole.requests.Timeout()
        self.assertEqual(ole.run(c, lambda _: None)['status'], 'PARTIAL')
        c.sign.assert_called_once()

    def test_http_success_business_failure(self):
        c = ole.OleClient({'headers': dict.fromkeys(('sessionId','oleWxOpenId','Device-Name','cityId'), 'test')})
        c.session = Mock()
        c.session.request.return_value.json.return_value = {'state_code': 3004, 'data': {}}
        with self.assertRaises(ValueError):
            c.state()

    def test_unrelated_endpoint_blocked(self):
        c = ole.OleClient({'headers': dict.fromkeys(('sessionId','oleWxOpenId','Device-Name','cityId'), 'test')})
        with self.assertRaises(ValueError):
            c.request('POST', 'purchase')


if __name__ == '__main__':
    unittest.main()
