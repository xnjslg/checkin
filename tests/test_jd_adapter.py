"""验证京东适配器不会把回执成功或登录失效误报为签到完成。"""

import unittest
from unittest.mock import Mock, patch

import jd_adapter


class ResultTests(unittest.TestCase):
    def test_official_npin_login_does_not_require_legacy_pin(self):
        path = jd_adapter.ROOT / ".runtime/sources/jd-litre/scripts/jd_web_signin.py"
        if not path.exists():
            self.skipTest("固定上游尚未下载")
        auth = {"cookies": {"thor": "test", "flash": "test", "__jda": "test.uuid", "npin": "test"}}
        module = jd_adapter.load_upstream(path, auth)
        cookies, _ = module.ensure_cookies()
        self.assertNotIn("pin", cookies)
        self.assertEqual(cookies["npin"], "test")
        self.assertNotIn("pin", module.NEED_KEYS)

    @patch("jd_adapter.time.sleep")
    @patch("jd_adapter.checked_state")
    def test_receipt_without_readback_is_failure(self, check, sleep):
        check.side_effect = [{"ok": True, "done": False}, {"ok": True, "done": False}]
        upstream = Mock()
        upstream.run_auto.return_value = {"ok": True, "state": "signed", "beans": 2}
        state, report = jd_adapter.run(upstream)
        self.assertEqual(state, "FAILED")
        self.assertFalse(report["reward_balance_verified"])

    @patch("jd_adapter.time.sleep")
    @patch("jd_adapter.checked_state")
    def test_verified_sign_is_not_balance_verification(self, check, sleep):
        check.side_effect = [{"ok": True, "done": False}, {"ok": True, "done": True}]
        upstream = Mock()
        upstream.run_auto.return_value = {"ok": True, "state": "signed", "beans": 2}
        state, report = jd_adapter.run(upstream)
        self.assertEqual(state, "COMPLETED")
        self.assertEqual(report["reward_receipt_beans"], 2)
        self.assertFalse(report["reward_balance_verified"])

    @patch("jd_adapter.checked_state", return_value={"ok": False, "login_expired": True})
    def test_expired_login_prevents_writes(self, check):
        upstream = Mock()
        self.assertEqual(jd_adapter.run(upstream)[0], "LOGIN")
        upstream.run_auto.assert_not_called()

    @patch("jd_adapter.checked_state", return_value={"ok": True, "done": True})
    def test_already_prevents_writes(self, check):
        upstream = Mock()
        self.assertEqual(jd_adapter.run(upstream)[0], "ALREADY")
        upstream.run_auto.assert_not_called()


if __name__ == "__main__":
    unittest.main()
