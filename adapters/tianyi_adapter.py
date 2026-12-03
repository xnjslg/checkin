"""为天翼 AirScript 提供会话、HTTP 传输和独立结果核验，保存脱敏运行报告。"""

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
DRAW_TASKS = ('TASK_SIGNIN', 'TASK_SIGNIN_PHOTOS', 'TASK_2022_FLDFS_KJ')
ENDPOINTS = {
    ('cloud.189.cn', '/api/portal/v2/getUserBriefInfo.action'),
    ('cloud.189.cn', '/api/portal/listGrow.action'),
    ('cloud.189.cn', '/api/portal/getUserSizeInfo.action'),
    ('cloud.189.cn', '/api/open/oauth2/getAccessTokenBySsKey.action'),
    ('api.cloud.189.cn', '/mkt/userSign.action'),
    ('api.cloud.189.cn', '/open/family/manage/getFamilyList.action'),
    ('api.cloud.189.cn', '/open/family/manage/exeFamilyUserSign.action'),
    ('m.cloud.189.cn', '/v2/drawPrizeMarketDetails.action'),
}


def mapping(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            root = ElementTree.fromstring(value)
            return {node.tag: node.text for node in root.iter() if len(node) == 0}
        except ElementTree.ParseError:
            pass
    return {}


def sign_status(value, family=False):
    data = mapping(value)
    if any(str(data[k]) not in ('0', '200', '') for k in ('errorCode', 'res_code') if k in data):
        return 'FAILED'
    amount = data.get('bonusSpace' if family else 'netdiskBonus')
    try:
        if float(amount) <= 0:
            return 'FAILED'
    except (TypeError, ValueError):
        return 'FAILED'
    flag = data.get('isSign')
    if flag is True or flag == 'true':
        return 'ALREADY'
    if flag is False or flag == 'false':
        return 'COMPLETED'
    # 家庭接口必须另有明确成功码；缺失个人签到状态不能当作已签到。
    if family and str(data.get('res_code')) == '0':
        return 'COMPLETED'
    return 'FAILED'


def draw_status(value):
    data = mapping(value)
    if data.get('errorCode') == 'User_Not_Chance':
        return 'NO_CHANCE'
    if data.get('errorCode') or not isinstance(data.get('prizeName'), str) or not data['prizeName'].strip():
        return 'FAILED'
    return 'COMPLETED'


def growth(value):
    """仅保留奖励流水字段，账号和会话信息不进入报告。"""
    data = mapping(value)
    rows = data.get('growList')
    if rows is None and str(data.get('res_code')) == '0' and data.get('space') == {}:
        return []
    if not isinstance(rows, list):
        return None
    return [{k: row[k] for k in ('taskName', 'changeTime', 'changeValue') if k in row}
            for row in rows if isinstance(row, dict)]


def summarize(events, done):
    stages = []
    for event in events:
        path, data = event['path'], mapping(event['data'])
        if path.endswith('/userSign.action'):
            stages.append({'task': '个人签到', 'status': sign_status(data),
                           'reward_mb': data.get('netdiskBonus')})
        elif path.endswith('/drawPrizeMarketDetails.action'):
            stages.append({'task': event['task'], 'status': draw_status(data),
                           'prize': data.get('prizeName'), 'code': data.get('errorCode')})
        elif path.endswith('/exeFamilyUserSign.action'):
            stages.append({'task': '家庭签到', 'status': sign_status(data, True),
                           'reward_mb': data.get('bonusSpace')})
    if done.get('login') is False:
        return {'status': 'LOGIN', 'stages': [], 'growth_before': None, 'growth_after': None}
    present = {row['task'] for row in stages}
    for task in ('个人签到', *DRAW_TASKS, '家庭签到'):
        if task not in present:
            if task == '家庭签到' and done.get('family_enabled') is False:
                stages.append({'task': task, 'status': 'DISABLED', 'reason': '当前接口已核验 HTTP 404'})
            else:
                stages.append({'task': task, 'status': 'FAILED'})
    grows = [growth(e['data']) for e in events if e['path'].endswith('/listGrow.action')]
    before = grows[0] if grows else None
    after = grows[-1] if len(grows) >= 2 else None
    statuses = {row['status'] for row in stages}
    good = bool(statuses & {'COMPLETED', 'ALREADY'})
    bad = 'FAILED' in statuses or done.get('failed') or before is None or after is None
    status = ('PARTIAL' if good else 'FAILED') if bad else ('COMPLETED' if 'COMPLETED' in statuses else 'ALREADY')
    today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
    sign_rows = []
    for row in after or []:
        try:
            day = datetime.fromtimestamp(float(row['changeTime']) / 1000, ZoneInfo('Asia/Shanghai')).date()
            if day == today and row.get('taskName') == '每日签到送空间':
                sign_rows.append(row)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    personal = next((s for s in stages if s['task'] == '个人签到'), {})
    verified = any(str(r.get('changeValue')) == str(personal.get('reward_mb')) for r in sign_rows)
    if good and not verified:
        status = 'PARTIAL'
    sizes = []
    for event in events:
        if event['path'].endswith('/getUserSizeInfo.action') and isinstance(event['data'], str):
            try:
                root = ElementTree.fromstring(event['data'])
                sizes.append({section: int(root.findtext(f'{section}/totalSize'))
                              for section in ('cloudCapacityInfo', 'familyCapacityInfo')})
            except (ElementTree.ParseError, ValueError, TypeError):
                continue
    return {'status': status, 'stages': stages, 'growth_before': before, 'growth_after': after,
            'personal_reward_verified': verified,
            'capacity_before_bytes': sizes[0] if sizes else None,
            'capacity_after_bytes': sizes[-1] if len(sizes) >= 2 else None,
            'endpoints': [{'path': e['path'], 'format': type(e['data']).__name__,
                           'fields': list(mapping(e['data'])),
                           'code': mapping(e['data']).get('errorCode', mapping(e['data']).get('res_code')),
                           'http_status': mapping(e['data']).get('http_status')}
                          for e in events]}


class Transport:
    def __init__(self, auth):
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json',
                                     'Referer': 'https://cloud.189.cn/web/main/'})
        cookies = auth.get('cookies', [])
        for cookie in cookies:
            domain = cookie['domain']
            if domain.lstrip('.') == '189.cn' or domain.lstrip('.').endswith('.189.cn'):
                self.session.cookies.set(cookie['name'], cookie['value'], domain=domain,
                                         path=cookie.get('path', '/'), secure=True)
        self.session_key = auth.get('sessionKey')
        self.events = []

    def request(self, message):
        url = message['url']
        parts = urlsplit(url)
        if parts.scheme != 'https' or (parts.hostname, parts.path) not in ENDPOINTS:
            raise ValueError('unexpected endpoint')
        query = parse_qs(parts.query)
        if parts.path.endswith('/drawPrizeMarketDetails.action'):
            if query.get('taskId', [''])[0] not in DRAW_TASKS or query.get('activityId') != ['ACT_SIGNIN']:
                raise ValueError('unexpected draw activity')
        headers = message.get('options', {}).get('headers', {})
        params = {}
        if parts.hostname == 'cloud.189.cn' and self.session_key and 'sessionKey' not in query:
            params['sessionKey'] = self.session_key
        try:
            response = self.session.get(url, headers=headers, params=params, timeout=20, allow_redirects=False)
            if response.status_code != 200:
                self.events.append({'path': parts.path, 'task': query.get('taskId', [''])[0],
                                    'data': {'transport_error': True, 'http_status': response.status_code}})
                raise ValueError('official HTTP error')
        except requests.RequestException:
            self.events.append({'path': parts.path, 'task': query.get('taskId', [''])[0],
                                'data': {'transport_error': True}})
            raise
        try:
            data = response.json()
        except ValueError:
            data = response.text
        if parts.path.endswith('/getUserBriefInfo.action') and isinstance(data, dict):
            if str(data.get('res_code')) == '0' and data.get('sessionKey'):
                self.session_key = data['sessionKey']
        self.events.append({'path': parts.path, 'task': query.get('taskId', [''])[0], 'data': data})
        return data


def execute(source, transport, mode='all'):
    node = shutil.which('node')
    if not node:
        raise ValueError('Node.js missing')
    done = {'failed': True}
    with subprocess.Popen([node, str(Path(__file__).with_name('tianyi_bridge.cjs')), str(source), mode],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, env={k: v for k, v in os.environ.items() if k != 'TIANYI_AUTH'}) as process:
        for line in process.stdout:
            message = json.loads(line)
            if message.get('type') == 'done':
                done = message
                break
            if message.get('type') != 'request':
                raise ValueError('invalid bridge message')
            try:
                reply = {'data': transport.request(message)}
            except (requests.RequestException, ValueError, KeyError):
                # 不转发含 URL、凭据或原始响应的异常文本。
                reply = {'error': 'official request failed'}
            process.stdin.write(json.dumps(reply) + '\n')
            process.stdin.flush()
        process.stdin.close()
        process.wait(timeout=5)
        if process.returncode:
            done = {'failed': True}
    return summarize(transport.events, done)


def main():
    os.umask(0o077)
    try:
        auth = json.loads(os.environ['TIANYI_AUTH'])
        if not auth.get('cookies') and not auth.get('sessionKey'):
            raise ValueError('missing session')
        result = execute(Path(sys.argv[1]).resolve(), Transport(auth))
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        result = {'status': 'FAILED', 'stages': [], 'reason': '会话配置、运行环境或接口异常'}
    folder = ROOT / '.runtime/reports' / datetime.now(ZoneInfo('Asia/Shanghai')).strftime('tianyi-%Y%m%d-%H%M%S-%f')
    folder.mkdir(mode=0o700, parents=True)
    (folder / 'verified.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    if result['status'] == 'PARTIAL':
        print('TIANYI COMPLETED\nTIANYI FAILED')
    else:
        print('TIANYI ' + result['status'])
    return 0 if result['status'] in ('COMPLETED', 'ALREADY') else 1


if __name__ == '__main__':
    sys.exit(main())
