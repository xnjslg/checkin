"""复用固定鸿星尔克签到 API，并回读当天签到日历与积分余额。"""

from datetime import datetime
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
BASE = 'https://hope.demogic.com/gic-wx-app'
SIGN = BASE + '/sign/member_sign.json'
INFO = BASE + '/sign/get-member-sign-info.json'
LEDGER = BASE + '/integral_record.json'


class APIError(Exception):
    """仅包含脱敏错误类别的接口异常。"""


class Transport:
    exceptions = requests.exceptions

    def __init__(self):
        self.session = requests.Session()
        self.session.trust_env = False

    def post(self, url, **kwargs):
        if url not in {SIGN, LEDGER}:
            raise APIError('不支持的写入接口')
        return self.session.post(url, allow_redirects=False, **kwargs)


def unwrap(raw, modern):
    if not isinstance(raw, dict):
        raise APIError('接口格式异常')
    code = str(raw.get('code' if modern else 'errcode', ''))
    if code not in ({'0', '0000'} if modern else {'0'}):
        raise APIError('接口拒绝请求：' + code[:16])
    value = raw.get('result' if modern else 'response')
    if value is None:
        raise APIError('接口缺少业务结果')
    return value


def today(info):
    rows = info.get('memberSignCalendar') if isinstance(info, dict) else None
    if not isinstance(rows, list):
        raise APIError('缺少签到日历')
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    found = [r for r in rows if isinstance(r, dict) and r.get('currentDayFlag') == 1
             and (r.get('year'), r.get('month'), r.get('day')) == (now.year, now.month, now.day)]
    if len(found) != 1 or found[0].get('signFlag') not in (0, 1):
        raise APIError('当天签到状态不明确')
    return found[0]


def balance(wrapped):
    if not isinstance(wrapped, dict) or wrapped.get('success') is not True:
        raise APIError('积分明细请求失败')
    result = unwrap(wrapped.get('result'), False)
    if not isinstance(result, dict):
        raise APIError('积分明细格式异常')
    total, frozen = result.get('accumulatPoints'), result.get('frozenPoints')
    if type(total) not in (int, float) or type(frozen) not in (int, float):
        raise APIError('缺少明确积分余额')
    return total - frozen


def rewards(day):
    rows = day.get('memberSignAwards')
    if not isinstance(rows, list):
        raise APIError('缺少奖励配置')
    return [{'type': r.get('type'), 'count': r.get('count')}
            for r in rows if isinstance(r, dict)]


class Client:
    def __init__(self, script, auth):
        if auth.get('memberId') in (None, '', '-1', '0'):
            raise APIError('尚未取得有效会员凭据')
        required = ('memberId', 'enterpriseId', 'unionid', 'openid', 'wxOpenid')
        if not all(isinstance(auth.get(k), str) and auth[k] for k in required):
            raise APIError('会员凭据不完整')
        self.auth = {k: auth[k] for k in required}
        self.auth['appid'] = 'wxa1f1fa3785a47c7d'
        spec = importlib.util.spec_from_file_location('erke_pinned_api', script)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.transport = Transport()
        self.module.requests = self.transport
        self.module.logger.disabled = True
        self.api = self.module.ErkeAPI(auth['memberId'], auth['enterpriseId'], auth['unionid'],
                                      auth['openid'], auth['wxOpenid'])

    def info(self):
        data = {**self.auth, **self.module.calculate_sign(self.auth['appid'], self.auth['memberId'])}
        r = self.transport.session.get(INFO, params=data, headers=self.api.get_headers(self.auth['enterpriseId']),
                                       timeout=30, allow_redirects=False)
        r.raise_for_status()
        return unwrap(r.json(), True)

    def points(self):
        return balance(self.api.get_integral_record(current_page=1, page_size=20))

    def sign(self):
        wrapped = self.api.member_sign()
        if wrapped.get('success') is not True:
            raise APIError('签到请求失败')
        return unwrap(wrapped.get('result'), True)


def run(client):
    before_day = today(client.info())
    before_points = client.points()
    expected = rewards(before_day)
    result = {'status': 'ALREADY', 'signed_before': before_day['signFlag'] == 1,
              'expected_rewards': expected, 'points_before': before_points,
              'scope': '每日签到；跳过一次性会员任务'}
    if before_day['signFlag'] == 0:
        # 请求后即使网络中断也不自动重试写入；回读失败交由下次运行确认。
        try:
            client.sign()
            result['request_accepted'] = True
        except (APIError, requests.RequestException, ValueError):
            result['request_accepted'] = False
    after_day = today(client.info())
    after_points = client.points()
    gain = after_points - before_points
    amounts = [r['count'] for r in expected if r['type'] == 'integral']
    expected_points = sum(amounts) if all(type(n) in (int, float) and n >= 0 for n in amounts) else None
    signed = after_day['signFlag'] == 1
    verified = signed and expected_points is not None and (result['signed_before'] or gain >= expected_points)
    if not result['signed_before']:
        result['status'] = 'COMPLETED' if verified else 'PARTIAL'
    elif not signed:
        result['status'] = 'FAILED'
    result.update(signed_after=signed, points_after=after_points, points_delta=gain,
                  expected_points=expected_points, points_verified=verified)
    return result


def main():
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        result = run(Client(Path(sys.argv[1]).resolve(), json.loads(os.environ['ERKE_AUTH'])))
    except (APIError, requests.RequestException, ValueError, KeyError, OSError, TypeError, IndexError):
        result = {'status': 'FAILED', 'reason': '会员凭据、接口响应或运行环境异常；未确认签到到账'}
    folder = ROOT / '.runtime/reports' / datetime.now(ZoneInfo('Asia/Shanghai')).strftime('erke-%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True, mode=0o700)
    (folder / 'verified.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print('ERKE COMPLETED\nERKE FAILED' if result['status'] == 'PARTIAL' else 'ERKE ' + result['status'])
    return 0 if result['status'] in {'COMPLETED', 'ALREADY'} else 1


if __name__ == '__main__':
    sys.exit(main())
