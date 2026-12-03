"""执行 Ole 免费每日签到，并回读官方状态和积分；沿用上游接口及当前小程序请求字段。"""
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo

import requests

BASE = 'https://ole-app.crvole.com.cn/vgdt_app_api/v1/vgdt-fea-app-member/front_api/'


class OleBusinessError(ValueError):
    def __init__(self, code):
        super().__init__('Ole 接口未确认成功')
        self.code = str(code) if str(code).isdigit() else 'UNKNOWN'


class OleClient:
    def __init__(self, auth):
        headers = auth['headers']
        required = ('sessionId', 'oleWxOpenId', 'Device-Name', 'cityId')
        if any(not isinstance(headers.get(k), str) or not headers[k] for k in required):
            raise ValueError('缺少 Ole 会话或城市配置')
        self.headers = headers
        self.session = requests.Session()
        self.session.trust_env = False

    def request(self, method, path, **kwargs):
        if (method, path) not in {('GET', 'member_sign'), ('POST', 'member_sign'),
                                  ('GET', 'members/query_member_info')}:
            raise ValueError('请求超出 Ole 签到范围')
        r = self.session.request(method, BASE + path, headers=self.headers,
                                 timeout=25, allow_redirects=False, **kwargs)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict) or str(data.get('state_code')) != '200':
            raise OleBusinessError(data.get('state_code') if isinstance(data, dict) else None)
        return data.get('data')

    def state(self):
        data = self.request('GET', 'member_sign')
        if not isinstance(data, dict) or data.get('sign_of_day') not in {'N', 'Y'}:
            raise ValueError('Ole 当天签到状态不明确')
        return data

    def points(self):
        data = self.request('GET', 'members/query_member_info', params={'refresh': 'true'})
        value = data.get('points') if isinstance(data, dict) else None
        if type(value) is not int or value < 0:
            raise ValueError('Ole 积分余额格式异常')
        return value

    def sign(self):
        # 当前小程序未选择门店时省略该字段，不套用上游示例门店。
        shop = self.headers.get('shopCode')
        return self.request('POST', 'member_sign', json={'enter_shop_code': shop} if shop else {})


def run(client, sleep=time.sleep):
    before = client.points()
    state = client.state()
    already = state['sign_of_day'] == 'Y'
    result = {'points_before': before, 'signed_before': already, 'scope': 'Ole 免费每日签到'}
    expected = 0
    if not already:
        cycle = state.get('cycle_sign_messages')
        days = state.get('succession_sign_day')
        if not isinstance(cycle, list) or not cycle or type(days) is not int or days < 0:
            raise ValueError('Ole 签到奖励规则不明确')
        row = cycle[days % len(cycle)]
        expected = row.get('integral') if isinstance(row, dict) else None
        if type(expected) is not int or expected <= 0:
            raise ValueError('Ole 签到奖励数量不明确')
    error = False
    error_code = None
    if not already:
        try:
            client.sign()
        except (ValueError, requests.RequestException) as exc:
            error = True
            error_code = exc.code if isinstance(exc, OleBusinessError) else type(exc).__name__
    after = before
    for delay in (0, 1, 2, 4):
        if delay:
            sleep(delay)
        state = client.state()
        after = client.points()
        if state['sign_of_day'] == 'Y' and (already or after-before >= expected):
            break
    verified = state['sign_of_day'] == 'Y' and (already or (not error and after-before >= expected))
    result.update(status=('ALREADY' if already else 'COMPLETED') if verified else 'PARTIAL',
                  points_after=after, points_delta=after-before,
                  signed_after=state['sign_of_day'] == 'Y', request_error=error,
                  points_verified=verified)
    result['expected_points'] = expected
    result['request_error_code'] = error_code
    return result


def main():
    os.umask(0o077)
    try:
        result = run(OleClient(json.loads(os.environ['OLE_AUTH'])))
    except (ValueError, KeyError, TypeError, requests.RequestException):
        result = {'status': 'FAILED', 'reason': '会话、网络或接口异常，未确认积分到账'}
    folder = Path(__file__).resolve().parents[1] / '.runtime/reports' / datetime.now(ZoneInfo('Asia/Shanghai')).strftime('huaruntong-ole-%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True, mode=0o700)
    (folder / 'verified.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print('OLE COMPLETED\nOLE FAILED' if result['status'] == 'PARTIAL' else 'OLE ' + result['status'])
    return 0 if result['status'] in {'COMPLETED', 'ALREADY'} else 1


if __name__ == '__main__':
    sys.exit(main())
