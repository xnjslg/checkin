"""验证华润通签到去重、积分到账与请求范围，使用隔离的接口替身。"""
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import Mock
import huaruntong_adapter as hrt


class HrtTest(TestCase):
    def client(self, before_signed='N', after_signed='S', balances=(20, 26), award=6):
        c = Mock()
        c.sign_state.side_effect = [{'isTodaySignin': before_signed}] + [{'isTodaySignin': after_signed}] * 4
        c.points.side_effect = [balances[0]] + [balances[1]] * 4
        c.sign.return_value = award
        return c

    def test_completed_requires_state_and_balance(self):
        c = self.client()
        r = hrt.run(c, sleep=lambda _: None)
        self.assertEqual(r['status'], 'COMPLETED')
        self.assertEqual(r['points_delta'], 6)
        c.sign.assert_called_once()

    def test_repeat_skips_sign(self):
        c = self.client(before_signed='S', balances=(26, 26))
        self.assertEqual(hrt.run(c)['status'], 'ALREADY')
        c.sign.assert_not_called()

    def test_receipt_does_not_replace_points(self):
        c = self.client(balances=(20, 20))
        r = hrt.run(c, sleep=lambda _: None)
        self.assertEqual(r['status'], 'PARTIAL')
        self.assertEqual(r['points_delta'], 0)

    def test_partial_balance_is_not_complete(self):
        self.assertEqual(hrt.run(self.client(balances=(20, 23)), sleep=lambda _: None)['status'], 'PARTIAL')

    def test_unsigned_after_write(self):
        self.assertEqual(hrt.run(self.client(after_signed='N'), sleep=lambda _: None)['status'], 'PARTIAL')

    def test_unknown_initial_state_never_writes(self):
        c = self.client(before_signed='?')
        with self.assertRaises(ValueError):
            hrt.run(c)
        c.sign.assert_not_called()

    def test_timeout_does_not_retry_write(self):
        c = self.client(after_signed='N', balances=(20, 20))
        c.sign.side_effect = hrt.requests.Timeout()
        self.assertEqual(hrt.run(c, sleep=lambda _: None)['status'], 'PARTIAL')
        c.sign.assert_called_once()

    def test_other_endpoints_blocked(self):
        with self.assertRaises(ValueError):
            hrt.RestrictedSession().post('https://example.com/collect')

    def test_pinned_module_import_without_login(self):
        p = Path(__file__).resolve().parents[1] / '.runtime/sources/hrt-lcmovie/wx-script/hrt.py'
        if not p.exists():
            self.skipTest('固定上游尚未准备')
        c = hrt.load_client(p, 'test-token')
        self.assertIsInstance(c.session, hrt.RestrictedSession)
        self.assertFalse(c.session.trust_env)
        self.assertEqual(c.token, 'test-token')


if __name__ == '__main__':
    main()
