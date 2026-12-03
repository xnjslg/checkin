"""验证模糊签到回执不能替代官方成长到账证据。"""

from types import SimpleNamespace
import unittest

from baidu_adapter import verified_status


class VerificationTests(unittest.TestCase):
    def test_ambiguous_upstream_success_requires_ledger(self):
        result = SimpleNamespace(status='warning', web_signin='今日已签到｜成长值未返回')
        self.assertEqual(verified_status(result, None), 'FAILED')
        self.assertEqual(verified_status(result, 0), 'FAILED')

    def test_pending_extra_reward_does_not_hide_verified_web_reward(self):
        result = SimpleNamespace(status='warning', web_signin='签到成功｜成长值+2')
        self.assertEqual(verified_status(result, 2), 'COMPLETED')
        result.status = 'fail'
        self.assertEqual(verified_status(result, 2), 'FAILED')


if __name__ == '__main__':
    unittest.main()
