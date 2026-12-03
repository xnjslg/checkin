"""按固定 Caiyun 上游协议连接当前 H5 会话，执行并独立核验免费签到。"""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlencode
import uuid
from zoneinfo import ZoneInfo
import requests

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / '.runtime/sources/caiyun-go'
BASE = 'https://m.mcloud.139.com'
UA = 'Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Mobile Safari/537.36'


def signed_today(result):
    flag = result.get('todaySignIn')
    if isinstance(flag, bool):
        return flag
    for day in result.get('cal') or []:
        if day.get('t') in (True, 1, '1'):
            if day.get('s') in (True, 1, '1', 'true'):
                return True
            if day.get('s') in (False, 0, '0', 'false'):
                return False
    return None


def snapshot(result):
    return {'signed': signed_today(result), **{k: result.get(k) for k in
        ('total', 'toReceive', 'nextMonthGet', 'signInPoints', 'curMonthBackup')}}


class CloudError(Exception):
    pass


class Caiyun:
    def __init__(self, phone, auth):
        self.phone, self.auth = phone, auth
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({'User-Agent': UA, 'Accept': '*/*'})
        self.tokens = {}
        self.events = []
        text = (SOURCE / 'backend/internal/core/auth/h5_signature.go').read_text()
        self.salt = re.search(r'const h5SignatureSalt = "([^"]+)"', text).group(1)

    def request(self, method, url, **kwargs):
        response = self.session.request(method, url, timeout=20, allow_redirects=False, **kwargs)
        try:
            data = response.json()
        except ValueError:
            raise CloudError(f'接口返回非 JSON，HTTP {response.status_code}') from None
        if not isinstance(data, dict):
            raise CloudError('接口没有返回业务状态对象')
        self.events.append({'path': url.split('?', 1)[0], 'http': response.status_code,
                            'code': data.get('code'), 'success': data.get('success')})
        if response.status_code != 200:
            raise CloudError(f'接口 HTTP {response.status_code}')
        return data

    def login(self, host='m.mcloud.139.com'):
        data = self.request('POST', 'https://orches.yun.139.com/orchestration/auth-rebuild/token/v1.0/querySpecToken',
            headers={'Authorization': self.auth}, json={'account': self.phone, 'toSourceId': '001005'})
        inner = (data.get('data') or {}).get('result') or {}
        if data.get('success') is not True or str(inner.get('resultCode', '0')) not in ('0', '0000'):
            raise CloudError('统一认证票据未成功签发')
        ticket = (data.get('data') or {}).get('token')
        if not ticket:
            raise CloudError('统一认证没有返回票据')
        referer = BASE + '/portal/mobilecloud/index.html?' + urlencode({
            'path': 'newsignin', 'sourceid': '1097', 'enableShare': 1, 'token': ticket, 'targetSourceId': '001005'})
        timestamp = self.request('GET', BASE + '/ycloud/api/timestamp')
        ts = str(timestamp.get('result') if str(timestamp.get('code')) == '0' else int(time.time() * 1000))
        rid, nonce = str(uuid.uuid4()), str(uuid.uuid4())
        signature = hashlib.md5((self.salt + rid + ts + nonce + self.salt).encode()).hexdigest()
        headers = {'Origin': BASE, 'Referer': referer, 'activityid': 'sign_in_3',
            'appversion': '13.2.5.0', 'x-request-id': rid, 'x-timestamp': ts,
            'x-nonce': nonce, 'x-signature': signature, 'showLoading': 'true'}
        data = self.request('POST', 'https://' + host + '/ycloud/auth-service/auth/tyrzLogin', headers=headers,
            json={'token': ticket, 'openAccount': 0, 'marketName': 'sign_in_3', 'sourceId': '1097'})
        token = (data.get('result') or {}).get('token')
        if str(data.get('code')) != '0' or not token:
            raise CloudError('签到会话登录失败，业务码 ' + str(data.get('code')))
        self.tokens[host] = token
        self.session.cookies.set('jwtToken', token, domain=host, path='/')
        return True

    def api(self, path, method='GET', host='m.mcloud.139.com', market='sign_in_3', **kwargs):
        headers = {'jwtToken': self.tokens[host], 'activityId': market,
            'appVersion': '13.2.5.0', 'Origin': BASE,
            'Referer': BASE + '/portal/mobilecloud/index.html?path=newsignin&sourceid=1097',
            'X-Requested-With': 'com.chinamobile.mcloud'}
        if os.environ.get('CAIYUN_DEVICE_ID'):
            headers['deviceId'] = os.environ['CAIYUN_DEVICE_ID']
        if path in ('signin/page/receiveV3', 'signin/page/doTaskPost'):
            headers['isDeviceId'] = 'true'
        data = self.request(method, 'https://' + host + '/ycloud/' + path, headers=headers, **kwargs)
        if str(data.get('code')) != '0':
            raise CloudError('活动接口业务码 ' + str(data.get('code')))
        return data.get('result')

    def info(self):
        result = self.api('signin/page/infoV3', params={'client': 'app'})
        if not isinstance(result, dict):
            raise CloudError('签到状态格式异常')
        return result


def main():
    client = Caiyun(os.environ['CAIYUN_PHONE'], os.environ['CAIYUN_AUTH'])
    report = {'status': 'FAILED'}
    try:
        client.login()
        before = client.info()
        report['before'] = snapshot(before)
        if '--inspect' not in sys.argv:
            if signed_today(before) is None:
                raise CloudError('未确认今日签到状态')
            if not signed_today(before):
                client.api('signin/page/startSignIn', params={'client': 'app'})
            after = client.info()
            report['after'] = snapshot(after)
            report['status'] = ('ALREADY' if signed_today(before) else 'COMPLETED') if signed_today(after) else 'FAILED'
            extra_names = [n.strip() for n in os.environ.get('CAIYUN_EXTRA_TASKS', '').split(',') if n.strip()]
            if extra_names:
                from caiyun_extra import Extras
                report['extra'] = Extras(client).run(extra_names)
                report['after'] = snapshot(client.info())
                if any(r.get('status') in ('failed', 'pending') for r in report['extra'].values()):
                    report['status'] = 'PARTIAL'
                elif any(r.get('status') == 'completed' for k, r in report['extra'].items() if k != 'cleanup'):
                    report['status'] = 'COMPLETED'
        else:
            report['status'] = 'INSPECTED'
        if report.get('after'):
            old, new = before.get('total'), report['after'].get('total')
            report['credited_clouds'] = new - old if type(old) is int and type(new) is int else None
        private = ROOT / 'secrets/caiyun-session-private.json'
        with os.fdopen(os.open(private, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
            json.dump({'tokens': client.tokens, 'cookies': requests.utils.dict_from_cookiejar(client.session.cookies)}, f)
    except (CloudError, requests.RequestException) as exc:
        report['error'] = str(exc) if isinstance(exc, CloudError) else type(exc).__name__
    report['events'] = client.events
    directory = ROOT / '.runtime/reports' / ('caiyun-' + datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d'))
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(directory / (str(time.time_ns()) + '.json'), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False))
    print('CAIYUN ' + report['status'])
    if report['status'] == 'PARTIAL':
        print('CAIYUN ALREADY\nCAIYUN FAILED')
    return 0 if report['status'] in ('INSPECTED', 'COMPLETED', 'ALREADY', 'PARTIAL') else 1


if __name__ == '__main__':
    raise SystemExit(main())
