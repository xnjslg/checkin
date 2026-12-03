"""复用固定华润通上游接口，独立核验签到状态及实际积分变化。"""

from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {'https://mid.huaruntong.cn/api/points/' + name for name in
           ('querySummary', 'queryWeekSignin', 'saveQuestionSignin')}


class RestrictedSession(requests.Session):
    def __init__(self):
        super().__init__()
        self.trust_env = False

    def request(self, method, url, **kwargs):
        if method.upper() != 'POST' or url not in ALLOWED:
            raise ValueError('请求超出华润通签到范围')
        kwargs['allow_redirects'] = False
        kwargs['timeout'] = 25
        return super().request(method, url, **kwargs)


def load_client(script, token):
    if not isinstance(token, str) or not token.strip():
        raise ValueError('缺少华润通登录会话')
    name = 'huaruntong_pinned_upstream'
    spec = importlib.util.spec_from_file_location(name, script)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    client = module.HRT(module.Account(server='', ref='', index=1))
    client.session.close()
    client.session = RestrictedSession()
    client.token = token.strip()
    return client


def signed(state):
    value = state.get('isTodaySignin') if isinstance(state, dict) else None
    if str(value).upper() not in {'S', 'N'}:
        raise ValueError('当天签到状态不明确')
    return str(value).upper() == 'S'


def points(client):
    value = client.points()
    if type(value) is not int or value < 0:
        raise ValueError('积分余额格式异常')
    return value


def run(client, sleep=time.sleep):
    before = points(client)
    already = signed(client.sign_state())
    result = {'signed_before': already, 'points_before': before, 'scope': '华润通每日签到和积分查询'}
    expected = 0
    request_error = False
    if not already:
        try:
            expected = client.sign()
            if type(expected) is not int or expected < 0:
                raise ValueError('签到回执缺少有效积分数量')
        except (ValueError, RuntimeError, requests.RequestException):
            request_error = True
    is_signed = already
    after = before
    for delay in (0, 1, 2, 4):
        if delay:
            sleep(delay)
        is_signed = signed(client.sign_state())
        after = points(client)
        if is_signed and (already or after - before >= expected):
            break
    gain = after - before
    # 接口报称增加的积分不能替代实际余额变化。
    verified = is_signed and (already or (not request_error and gain >= expected and expected > 0))
    status = ('ALREADY' if already else 'COMPLETED') if verified else 'PARTIAL'
    result.update(status=status, signed_after=is_signed, points_after=after, points_delta=gain,
                  expected_points=expected, request_error=request_error, points_verified=verified)
    return result


def main():
    os.umask(0o077)
    try:
        result = run(load_client(Path(sys.argv[1]).resolve(), os.environ['HRT_TOKEN']))
    except (KeyError, IndexError, ValueError, RuntimeError, requests.RequestException, OSError):
        result = {'status': 'FAILED', 'reason': '会话、网络或接口异常，未确认积分到账'}
    folder = ROOT / '.runtime/reports' / datetime.now(ZoneInfo('Asia/Shanghai')).strftime('huaruntong-wx-%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True, mode=0o700)
    (folder / 'verified.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print('HRT COMPLETED\nHRT FAILED' if result['status'] == 'PARTIAL' else 'HRT ' + result['status'])
    return 0 if result['status'] in {'COMPLETED', 'ALREADY'} else 1


if __name__ == '__main__':
    sys.exit(main())
