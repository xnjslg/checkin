"""覆盖签到状态和错误回执，防止把字符串零或 HTTP 200 当作签到成功。"""
import unittest
from unittest.mock import Mock

from caiyun_adapter import Caiyun, CloudError, signed_today


class CaiyunVerificationTests(unittest.TestCase):
    def test_calendar_string_zero_is_not_signed(self):
        self.assertFalse(signed_today({'cal': [{'t': True, 's': '0'}]}))
        self.assertTrue(signed_today({'cal': [{'t': True, 's': '1'}]}))

    def test_missing_or_other_day_state_is_unknown(self):
        self.assertIsNone(signed_today({'total': 3}))
        self.assertIsNone(signed_today({'cal': [{'t': False, 's': True}]}))

    def test_http_success_with_business_failure_is_rejected(self):
        client = object.__new__(Caiyun)
        client.tokens = {'m.mcloud.139.com': 'test'}
        client.request = Mock(return_value={'code': 90001, 'result': {'todaySignIn': True}})
        with self.assertRaises(CloudError):
            client.info()

    def test_request_does_not_retry_or_accept_non_object(self):
        client = object.__new__(Caiyun)
        client.session = Mock()
        client.events = []
        client.session.request.return_value.status_code = 200
        client.session.request.return_value.json.return_value = []
        with self.assertRaises(CloudError):
            client.request('GET', 'https://m.mcloud.139.com/ycloud/signin/page/startSignIn')
        client.session.request.assert_called_once()


if __name__ == '__main__':
    unittest.main()
