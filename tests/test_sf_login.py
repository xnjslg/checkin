"""离线验证顺丰自动登录的身份核对、令牌隔离及会话保存。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests
import sf_login


class LoginTest(unittest.TestCase):
    def settings(self):
        return {'base_url': 'http://127.0.0.1:18080', 'protocol_token': 'local-secret', 'ref': '1'}

    def auth(self):
        return {'device_id': 'existing-device', 'cookies': [
            {'name': '_login_mobile_', 'value': 'same-account', 'domain': sf_login.SF_HOST}]}

    def sessions(self, phone='same-account', code='one-use-code'):
        local, official = Mock(), Mock()
        official.headers = {}
        local.post.return_value.json.return_value = {'code': 0, 'data': {'result': {'code': code}}}
        official.get.return_value.json.return_value = {'sessionId': 'new-session', 'openid': 'account'}
        official.cookies = requests.cookies.RequestsCookieJar()
        for key, value in {'sessionId': 'new-cookie', '_login_mobile_': phone, '_login_user_id_': 'user'}.items():
            official.cookies.set(key, value, domain=sf_login.SF_HOST)
        return local, official

    def test_refresh_keeps_device_and_local_token_off_official_requests(self):
        local, official = self.sessions()
        with patch.object(sf_login.requests, 'Session', side_effect=[local, official]), patch.object(sf_login, 'follow_official'):
            result = sf_login.refresh(self.auth(), self.settings())
        self.assertEqual(result['device_id'], 'existing-device')
        self.assertEqual(sf_login.cookie_values(result)['sessionId'], 'new-cookie')
        self.assertEqual(local.post.call_args.kwargs['headers']['Authorization'], 'Bearer local-secret')
        self.assertNotIn('Authorization', official.get.call_args.kwargs.get('headers', {}))
        self.assertFalse(official.get.call_args.kwargs['allow_redirects'])

    def test_wrong_account_rejected(self):
        with patch.object(sf_login.requests, 'Session', side_effect=self.sessions(phone='other-account')), patch.object(sf_login, 'follow_official'):
            with self.assertRaisesRegex(sf_login.LoginError, '手机号不一致'):
                sf_login.refresh(self.auth(), self.settings())

    def test_empty_code_never_sent_to_sf(self):
        local, official = self.sessions(code='')
        with patch.object(sf_login.requests, 'Session', side_effect=[local, official]):
            with self.assertRaises(sf_login.LoginError):
                sf_login.refresh(self.auth(), self.settings())
        official.get.assert_not_called()

    def test_external_redirect_rejected(self):
        session = Mock()
        with self.assertRaises(sf_login.LoginError):
            sf_login.follow_official(session, 'https://example.com/')
        session.get.assert_not_called()

    def test_persist_preserves_config_and_private_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'sf.json'
            path.write_text(json.dumps({'SF_AUTH': '{}', 'SF_YYB_CONFIG': 'private-config'}))
            sf_login.persist(self.auth(), path)
            self.assertEqual(json.loads(path.read_text())['SF_YYB_CONFIG'], 'private-config')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == '__main__':
    unittest.main()
