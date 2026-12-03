"""验证永辉奖励请求的只读边界、未知结果保护及空任务处理。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import requests
import yonghui_adapter as adapter
import yonghui_login as yh


class RewardsTests(unittest.TestCase):
    def make_client(self, folder, readonly=False):
        settings = {'session_file': str(Path(folder) / 'session.json'), 'shop_id': 'test',
                    'city_id': '13', 'seller_id': 22}
        obj = adapter.Rewards({'params': {'memberId': 'test'}, 'userKey': 'test'},
                              settings, readonly)
        self.addCleanup(obj.close)
        return obj

    def test_readonly_cannot_sign(self):
        with tempfile.TemporaryDirectory() as folder:
            io = self.make_client(folder, True)
            io.client.session.request = Mock()
            with self.assertRaises(yh.LoginError):
                io.call('sign', {})
            io.client.session.request.assert_not_called()

    def test_timeout_is_not_replayed_in_new_process(self):
        with tempfile.TemporaryDirectory() as folder:
            io = self.make_client(folder)
            io.client.session.request = Mock(side_effect=requests.Timeout())
            with self.assertRaises(yh.LoginError):
                io.call('sign', {})
            again = self.make_client(folder)
            again.client.session.request = Mock()
            with self.assertRaisesRegex(yh.LoginError, '结果未知'):
                again.call('sign', {})
            again.client.session.request.assert_not_called()

    def test_explicit_rejection_cached(self):
        with tempfile.TemporaryDirectory() as folder:
            io = self.make_client(folder)
            response = Mock(status_code=200)
            response.json.return_value = {'code': 2004, 'data': None}
            io.client.session.request = Mock(return_value=response)
            self.assertEqual(io.call('sign', {}), io.call('sign', {}))
            io.client.session.request.assert_called_once()

    def test_empty_task_does_not_imply_completed(self):
        self.assertEqual(adapter.summarize('credit_tasks', {'code': 0, 'data': None})['status'],
                         'no_tasks')

    def test_success_code_without_balance_change_is_unconfirmed(self):
        response = {'code': 0, 'data': {'signflag': True, 'signcredit': None}}
        self.assertEqual(adapter.outcome(response, 0), 'UNCONFIRMED')
        self.assertEqual(adapter.outcome(response, 5), 'COMPLETED')


if __name__ == '__main__':
    unittest.main()
