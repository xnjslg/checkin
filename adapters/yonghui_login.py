"""通过本机 YYB 登录永辉，核对账号并查询积分；不执行奖励任务。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlsplit
import uuid

import requests

APPID = 'wxc9cf7c95499ee604'
BASE = 'https://activity.yonghuivip.com/api/'
DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / 'secrets/yonghui/login.json'
# 官方小程序 886 的公开客户端签名算法。
SALT = ''.join(chr(pow(ord(c), 269, 851)) for c in bytes.fromhex(
    'ca84c795caadc682cca8c39fc5a853cca5c280ca84cca1cc9acc9acca8c7b7').decode())
PATHS = {
    'identity': 'web/passport/member/miniprogram/identity/775',
    'login': 'web/passport/miniprogram/silentLogin/990',
    'profile': 'web/user/member/getinfo/760',
    'credit': 'web/coupon/credit/details/',
}


class LoginError(Exception):
    """仅包含阶段或固定原因，不回显凭据和请求地址。"""


def persist(path, value):
    """验证成功后原子保存，临时文件和最终文件均仅本人可读。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(fd, 'w') as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.write('\n')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sign(params, body_text=''):
    value = SALT + ''.join(str(k) + str(v) for k, v in sorted(params.items())
                           if v is not None and k != 'sign')
    return hashlib.md5((value + body_text).encode()).hexdigest()


def encode_biz(value):
    digits = "$-_+!*'(),"
    return ''.join(digits[int(c)] if '0' <= c <= '9' else
                   chr((ord(c) - 97 - 5) % 26 + 97) if 'a' <= c <= 'z' else
                   chr((ord(c) - 65 + 4) % 26 + 65) if 'A' <= c <= 'Z' else
                   '0' if c == '.' else c for c in value)


def payload(response, stage):
    if response.status_code != 200:
        raise LoginError(stage + ' HTTP 请求失败或发生跳转')
    data = response.json()
    if not isinstance(data, dict) or data.get('code') != 0:
        code = data.get('code') if isinstance(data, dict) else None
        # 仅数字业务码允许进入日志，服务端消息可能含个人信息。
        suffix = str(code) if isinstance(code, int) else '未知'
        raise LoginError(stage + '业务失败，代码 ' + suffix)
    if not isinstance(data.get('data'), dict):
        raise LoginError(stage + '响应结构不完整')
    return data['data']


class Client:
    def __init__(self, state):
        self.params = dict(state['params'])
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 MicroMessenger/8.0.50',
            'Referer': f'https://servicewechat.com/{APPID}/886/page-frame.html',
            'Accept': 'application/json',
            'X-YH-Context': 'origin=wechatmini&morse=1',
            'X-YH-Biz-Params': encode_biz(
                f'lat=&lng=&addressId=&appid={APPID}&cityid=&shopid=&sellerid=&area='),
        })
        if state.get('userKey'):
            self.session.headers['userKey'] = state['userKey']

    def call(self, stage, **extra):
        params = {**self.params, **extra, 'timestamp': int(time.time() * 1000)}
        params['sign'] = sign(params)
        try:
            response = self.session.get(BASE + PATHS[stage], params=params,
                                        timeout=25, allow_redirects=False)
            return payload(response, stage)
        except (requests.RequestException, ValueError):
            raise LoginError(stage + '请求或响应解析失败') from None

    def close(self):
        self.session.close()


def get_code(settings):
    cfg = json.loads(Path(settings['yyb_config']).read_text())
    base = cfg['base_url'].rstrip('/')
    parts = urlsplit(base)
    if (parts.scheme != 'http' or parts.hostname != '127.0.0.1' or parts.port != 18080
            or parts.path or parts.query or parts.fragment or parts.username or parts.password):
        raise LoginError('YYB 必须使用本机 127.0.0.1:18080 服务')
    with requests.Session() as local:
        local.trust_env = False
        try:
            response = local.post(base + '/wxapp/getCode',
                                  headers={'Authorization': 'Bearer ' + cfg['protocol_token']},
                                  json={'ref': str(cfg['ref']), 'app_id': APPID},
                                  timeout=55, allow_redirects=False)
            data = payload(response, 'YYB 取码')
            code = (data.get('result') or {}).get('code')
            if not isinstance(code, str) or not code:
                raise LoginError('YYB 未返回小程序 code')
            return code
        except (requests.RequestException, ValueError):
            raise LoginError('YYB 取码请求失败') from None


def refresh(settings):
    device_file = Path(settings['device_file'])
    if not device_file.exists():
        persist(device_file, {'deviceid': str(uuid.uuid4()), 'jysessionid': str(uuid.uuid4())})
    device = json.loads(device_file.read_text())
    state = {'params': {
        'channel': 512, 'platform': 'wechatminiprogram', 'v': '12.10.0.123',
        'app_version': '12.10.0.123', 'appid': APPID, 'appType': 'mini',
        'productLine': 'YhStore', 'deviceid': device['deviceid'],
        'jysessionid': device['jysessionid'],
    }}
    client = Client(state)
    try:
        identity = client.call('identity', code=get_code(settings))
        if not identity.get('openid'):
            raise LoginError('永辉未返回微信身份')
        client.params['openId'] = identity['openid']
        if identity.get('unionid'):
            client.params['wechatunionid'] = identity['unionid']
        login = client.call('login')
        if login.get('loginMark') != 0 or not login.get('userKey') or not login.get('uid'):
            raise LoginError('永辉未恢复会员会话，需在官方小程序完成账号绑定')
        client.params['memberId'] = login['uid']
        return {'params': client.params, 'userKey': login['userKey']}
    finally:
        client.close()


def verify(state, settings):
    if not state.get('userKey'):
        raise LoginError('缺少永辉 userKey')
    client = Client(state)
    try:
        profile = client.call('profile')
        member = str(profile.get('memberid', ''))
        if (str(profile.get('mobile', '')) != settings['expected_mobile']
                or not member or member != str(state['params'].get('memberId', ''))
                or (settings.get('expected_member_id')
                    and member != str(settings['expected_member_id']))):
            raise LoginError('永辉账号身份不匹配，未保存会话')
        credit = client.call('credit', page=0)
        if not isinstance(credit.get('credit'), (int, float)):
            raise LoginError('积分查询缺少余额，未保存会话')
        return {'identity_verified': True, 'phone_last4': settings['expected_mobile'][-4:],
                'credit': credit['credit'], 'expiring_credit': credit.get('expiringcredit')}
    finally:
        client.close()


def ensure_session(settings, force_refresh=False):
    path = Path(settings['session_file'])
    reused = path.exists() and not force_refresh
    state = json.loads(path.read_text()) if reused else refresh(settings)
    result = verify(state, settings)
    if not reused:
        persist(path, state)
    return {**result, 'login_reused': reused, 'reward_actions_executed': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--refresh', action='store_true', help='重新通过 YYB 换取并验证会话')
    args = parser.parse_args()
    try:
        result = ensure_session(json.loads(args.config.read_text()), args.refresh)
    except LoginError as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print(json.dumps({'ok': False, 'error': '配置或会话格式无效'}, ensure_ascii=False))
        return 1
    print(json.dumps({'ok': True, **result}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
