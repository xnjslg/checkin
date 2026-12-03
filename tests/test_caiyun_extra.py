"""验证移动云盘额外动作的失败判定、重复发送保护与清理范围。"""
import unittest
from unittest.mock import Mock, patch
from datetime import datetime
from zoneinfo import ZoneInfo
from caiyun_adapter import CloudError
from caiyun_extra import Extras, check, finished


class ExtrasTests(unittest.TestCase):
    def instance(self):
        obj = Extras.__new__(Extras)
        obj.c = Mock(phone='test')
        obj.now = datetime(2024, 12, 1, tzinfo=ZoneInfo('Asia/Shanghai'))
        obj.state = {'files': [], 'links': [], 'runs': {}}
        obj.persist = Mock()
        return obj

    def test_contradictory_success_is_failure(self):
        for value in [{'success': False, 'code': 0}, {'success': True, 'code': 90001}, {}]:
            with self.assertRaises(CloudError):
                check(value)

    def test_share_today_can_be_done_while_month_pending(self):
        self.assertTrue(finished({'id': 434, 'state': 'WAIT', 'button': {'app': {'text': '今日已完成'}}}))
        self.assertFalse(finished({'id': 434, 'state': 'WAIT', 'button': {'appcard': {'text': '今日已完成'}}}))

    def test_unknown_mail_delivery_never_resends(self):
        obj = self.instance()
        obj.state['runs']['mail:2024-12'] = {'status': 'sending'}
        obj.table = Mock(return_value={1004: {'id': 1004, 'state': 'WAIT'}})
        obj.mail_request = Mock()
        with patch.dict('os.environ', {'CAIYUN_MAIL_TO': 'recipient@example.invalid', 'CAIYUN_MAIL_APPROVED_TO': 'recipient@example.invalid'}):
            self.assertEqual(obj.mail()['status'], 'pending')
        obj.mail_request.assert_not_called()
        obj.c.api.assert_not_called()

    def test_mail_recipient_requires_matching_explicit_confirmation(self):
        cases = ({}, {'CAIYUN_MAIL_TO': 'recipient@example.invalid'},
                 {'CAIYUN_MAIL_TO': 'recipient@example.invalid',
                  'CAIYUN_MAIL_APPROVED_TO': 'different@example.invalid'},
                 {'CAIYUN_MAIL_TO': 'a@example.invalid,b@example.invalid',
                  'CAIYUN_MAIL_APPROVED_TO': 'a@example.invalid,b@example.invalid'})
        for env in cases:
            with self.subTest(env=env), patch.dict('os.environ', env, clear=True):
                obj = self.instance()
                obj.table = Mock()
                with self.assertRaises(CloudError):
                    obj.mail()
                obj.table.assert_not_called()
                obj.c.api.assert_not_called()

    def test_cleanup_only_owns_recorded_files_and_waits_for_revoke(self):
        obj = self.instance()
        obj.state.update(files=['owned'], links=['owned-link'])
        obj.share_request = Mock(side_effect=CloudError('reject'))
        obj.cloud = Mock()
        with self.assertRaises(CloudError):
            obj.cleanup()
        obj.cloud.assert_not_called()
        self.assertEqual(obj.state['files'], ['owned'])

    def test_ambiguous_file_action_does_not_upload_again(self):
        obj = self.instance()
        obj.state['runs']['106:2024-12-01'] = {'status': 'started'}
        obj.table = Mock(return_value={106: {'id': 106, 'state': 'WAIT'}})
        obj.upload = Mock()
        self.assertEqual(obj.file_task(106)['status'], 'pending')
        obj.upload.assert_not_called()

    def test_claim_ack_without_balance_increase_is_not_success(self):
        obj = self.instance()
        initial = {'total': 3, 'toReceive': 6, 'receiveList': [{'recordId': 123, 'cloudType': 0}]}
        obj.c.info.side_effect = [initial, initial, {'total': 3, 'toReceive': 0, 'receiveList': []}]
        obj.c.api.return_value = {'receive': 6, 'total': 3}
        with patch.dict('os.environ', {'CAIYUN_DEVICE_ID': 'issued-device'}):
            with self.assertRaises(CloudError):
                obj.claim()
        self.assertEqual(obj.state['runs']['claim:123']['status'], 'started')

    def test_recommendation_stop_survives_next_run(self):
        obj = self.instance()
        obj.c.tokens = {'m.mcloud.139.com': 'test'}
        obj.c.info.return_value = {'total': 144}
        obj.c.request.return_value = {'code': 0, 'result': []}
        obj.state['runs']['shake:2024-12-01:0'] = {'status': 'completed', 'spent': 0, 'stop_reason': 'recommendation'}
        self.assertEqual(obj.shake()['status'], 'already')
        for call in obj.c.request.call_args_list:
            self.assertNotIn('shakeIt', call.args[1])


if __name__ == '__main__':
    unittest.main()
