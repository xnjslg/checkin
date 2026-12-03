"""验证永辉登录的官方签名、账号约束及私有会话保存边界。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import yonghui_login as yh


class YonghuiLoginTests(unittest.TestCase):
    def test_signature_matches_official_client_vector(self):
        self.assertEqual(yh.sign({'channel': 512, 'platform': 'wechatminiprogram',
                                  'v': '12.10.0.123', 'memberId': '123', 'timestamp': 1}),
                         '649c339ca6405b297d79881f8769ddb9')

    def test_post_signature_matches_official_client_vector(self):
        self.assertEqual(yh.sign({'channel': 512, 'platform': 'wechatminiprogram',
                                  'v': '12.10.0.123', 'memberId': '123', 'timestamp': 1},
                                 '{"shopId":"test","createTeamFlag":false}'),
                         '97c881bd5d5eaaea044c6eb5efba5f0e')

    def test_wrong_account_stops_before_credit(self):
        with patch.object(yh, 'Client') as factory:
            factory.return_value.call.return_value = {'memberid': '123', 'mobile': 'wrong'}
            with self.assertRaisesRegex(yh.LoginError, '身份不匹配'):
                yh.verify({'params': {'memberId': '123'}, 'userKey': 'test'},
                          {'expected_mobile': 'expected'})
            factory.return_value.call.assert_called_once_with('profile')

    def test_failed_refresh_preserves_original(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'session.json'
            path.write_text('{"original":true}')
            with patch.object(yh, 'refresh', return_value={}), patch.object(
                    yh, 'verify', side_effect=yh.LoginError('身份不匹配')):
                with self.assertRaises(yh.LoginError):
                    yh.ensure_session({'session_file': str(path)}, force_refresh=True)
            self.assertEqual(json.loads(path.read_text()), {'original': True})

    def test_reuse_failure_does_not_relogin(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'session.json'
            path.write_text('{}')
            with patch.object(yh, 'refresh') as refresh, patch.object(
                    yh, 'verify', side_effect=yh.LoginError('签名或网络失败')):
                with self.assertRaises(yh.LoginError):
                    yh.ensure_session({'session_file': str(path)})
                refresh.assert_not_called()

    def test_private_atomic_save(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'session.json'
            yh.persist(path, {'test': True})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(path.read_text()), {'test': True})

    def test_redirect_rejected(self):
        response = Mock(status_code=302)
        with self.assertRaisesRegex(yh.LoginError, '跳转'):
            yh.payload(response, 'profile')
        response.json.assert_not_called()

    def test_yyb_token_cannot_go_to_remote_host(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder) / 'yyb.json'
            cfg.write_text(json.dumps({'base_url': 'http://example.org:18080',
                                       'protocol_token': 'private', 'ref': 'test'}))
            with patch.object(yh.requests, 'Session') as session:
                with self.assertRaises(yh.LoginError):
                    yh.get_code({'yyb_config': str(cfg)})
                session.assert_not_called()

    def test_official_session_has_no_yyb_authorization(self):
        client = yh.Client({'params': {}, 'userKey': 'test'})
        try:
            self.assertNotIn('Authorization', client.session.headers)
            self.assertEqual(client.session.headers['userKey'], 'test')
        finally:
            client.close()


if __name__ == '__main__':
    unittest.main()
