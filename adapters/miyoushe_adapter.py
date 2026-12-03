"""调用固定版本米游社社区接口，记录脱敏回执与米游币余额。"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import miyoushe_missions

ROOT = Path(__file__).resolve().parents[1]


def load_upstream(path):
    spec = importlib.util.spec_from_file_location('miyoushe_upstream', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def request(up, method, url, **kwargs):
    # 每项请求仅发送一次，网络不明时留待下次运行核对。
    try:
        data = up.SESSION.request(method, url, timeout=(7, 20), **kwargs).json()
        return data if isinstance(data, dict) else {'retcode': -1}
    except Exception:
        return {'retcode': -1}


def points(up, auth):
    result = request(up, 'GET', up.MI_TASKS_URL,
                     headers={'User-Agent': up.MI_UA, 'Referer': 'https://webstatic.mihoyo.com',
                              'Cookie': auth['web_cookie']}, params={'point_sn': 'myb'})
    data = result.get('data') or {}
    return {'retcode': result.get('retcode'), **{
        key: data[key] for key in ('total_points', 'already_received_points',
                                  'today_total_points', 'can_get_points', 'is_unclaimed', 'states')
        if key in data}}


def sign(up, auth):
    report = {'before': points(up, auth), 'partitions': []}
    for index, gid in enumerate(('2', '6', '8')):
        if index:
            time.sleep(2)
        body = json.dumps({'gids': gid}, separators=(',', ':'))
        response = request(up, 'POST', up.MI_BBS_SIGN_URL,
                           headers=up.mi_app_headers(auth, body), data=body)
        code = response.get('retcode')
        row = {'gid': gid, 'name': up.MI_BBS_PARTITIONS[gid], 'retcode': code}
        if code == 1034:
            row['reason'] = 'verification_required'
        reward = (response.get('data') or {}).get('points')
        if isinstance(reward, (int, str)):
            row['points'] = reward
        report['partitions'].append(row)
        if code not in (0, 1008):
            break
    report['after'] = points(up, auth)
    codes = [row['retcode'] for row in report['partitions']]
    if -100 in codes:
        status = 'LOGIN'
    elif len(codes) != 3 or any(code not in (0, 1008) for code in codes):
        status = 'FAILED'
    else:
        status = 'COMPLETED' if 0 in codes else 'ALREADY'
    report['status'] = status
    return report


def finish_report(up, auth, report):
    """签到被明确要求验证时，独立检查已授权日常任务；不重放签到。"""
    report['sign_status'] = report['status']
    statuses = [report['status']]
    captcha_only = (
        report['status'] == 'FAILED'
        and report.get('after', {}).get('retcode') == 0
        and bool(report.get('partitions'))
        and report['partitions'][-1].get('retcode') == 1034
        and all(row.get('retcode') in (0, 1008, 1034) for row in report['partitions'])
    )
    if report['status'] in ('COMPLETED', 'ALREADY') or captcha_only:
        report['daily_missions'] = miyoushe_missions.run(up, auth, request, points)
        statuses.append(report['daily_missions']['status'])
        report['after'] = report['daily_missions'].get('after', report['after'])
    failed = any(status not in ('COMPLETED', 'ALREADY') for status in statuses)
    report['status'] = ('PARTIAL' if failed and any(s in ('COMPLETED', 'ALREADY') for s in statuses)
                        else statuses[-1] if failed else 'COMPLETED' if 'COMPLETED' in statuses else 'ALREADY')
    return report, statuses


def main():
    os.umask(0o077)
    auth = json.loads(os.environ['MIYOUSHE_AUTH'])
    for key in ('stoken', 'stuid', 'mid', 'device_id', 'web_cookie'):
        if not auth.get(key):
            print('MIYOUSHE LOGIN')
            return 1
    up = load_upstream(sys.argv[1])
    report, statuses = finish_report(up, auth, sign(up, auth))
    failed = any(status not in ('COMPLETED', 'ALREADY') for status in statuses)
    stamp = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d-%H%M%S-%f')
    folder = ROOT / '.runtime' / 'reports' / f'miyoushe-{stamp}'
    folder.mkdir(parents=True, mode=0o700)
    (folder / 'verified.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    for status in statuses:
        print('MIYOUSHE ' + status)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
