"""复用固定顺丰上游任务函数，补充官方新版签到与任务渠道并回查奖励。"""

from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime
import hashlib
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
import sf_login

ROOT = Path(__file__).resolve().parents[1]
BASE = 'https://mcs-mimp-web.sf-express.com'
PREFIX = '/mcs-mimp/commonPost/'
QUERY = PREFIX + '~memberNonactivity~integralTaskStrategyService~queryPointTaskAndSignFromES'
SIGN = PREFIX + '~memberNonactivity~integralTaskSignPlusService~automaticSignFetchPackage'
FINISH = '/mcs-mimp/commonRoutePost/memberEs/taskRecord/finishTask'
REWARD = PREFIX + '~memberNonactivity~integralTaskStrategyService~fetchIntegral'
PERSONAL = PREFIX + '~memberIntegral~userInfoService~personalInfoNew'
TODAY = PREFIX + '~memberNonactivity~integralSignV2Service~getTodaySign'
NEW_SIGN = PREFIX + '~memberNonactivity~integralSignV2Service~sign'
ALLOWED = {QUERY, SIGN, FINISH, REWARD, PERSONAL, TODAY, NEW_SIGN}


def eligible(task):
    """按官方任务周期和动作类型选择每日浏览任务，完成状态由运行流程处理。"""
    return (task.get('taskPeriod') in ('D', 'W', 'M') and task.get('actionType') in ('06', '07')
            and not re.search(r'寄件|关注|设置|绑定|实名|授权|邀请|购买|开通|参与积分', task.get('title', ''))
            and all(task.get(k) for k in ('taskCode', 'taskId', 'strategyId')))


def load_upstream(path):
    previous = sys.modules.get('notify')
    sys.modules['notify'] = None
    try:
        spec = importlib.util.spec_from_file_location('sf_pinned_upstream', path)
        module = importlib.util.module_from_spec(spec)
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            spec.loader.exec_module(module)
        module.Log = lambda *args, **kwargs: None
        return module
    finally:
        if previous is None:
            sys.modules.pop('notify', None)
        else:
            sys.modules['notify'] = previous


class Client:
    def __init__(self, auth):
        self.session = requests.Session()
        self.session.trust_env = False
        for cookie in auth['cookies']:
            if cookie['domain'] != 'mcs-mimp-web.sf-express.com':
                raise ValueError('unexpected cookie domain')
            self.session.cookies.set(cookie['name'], cookie['value'], domain=cookie['domain'], secure=True)
        self.session.headers.update({'user-agent': 'Mozilla/5.0', 'content-type': 'application/json',
                                     'platform': 'MINI_PROGRAM', 'channel': 'wxwdsj',
                                     'referer': BASE + '/home'})
        self.device_id = auth['device_id']
        self.last = {}

    def request(self, url, data=None, req_type='post', **kwargs):
        parts = urlsplit(url)
        if parts.scheme != 'https' or parts.hostname != 'mcs-mimp-web.sf-express.com' or parts.path not in ALLOWED or req_type.lower() != 'post':
            raise ValueError('unexpected action')
        timestamp = str(int(time.time() * 1000))
        # 与当前官方网页的请求拦截器一致，修正旧上游签名中的分隔符。
        text = f'token=wwesldfs29aniversaryvdld29&timestamp={timestamp}&sysCode=MCS-MIMP-CORE'
        headers = {'timestamp': timestamp, 'sysCode': 'MCS-MIMP-CORE',
                   'signature': hashlib.md5(text.encode()).hexdigest()}
        try:
            response = self.session.post(url, json=data or {}, headers=headers, timeout=20, allow_redirects=False)
            if response.status_code != 200:
                result = {'success': False, 'http_status': response.status_code}
            else:
                result = response.json()
                if not isinstance(result, dict):
                    result = {'success': False, 'format_error': True}
        except (requests.RequestException, ValueError):
            result = {'success': False, 'transport_error': True}
        self.last[parts.path] = result
        return result

    def query(self, channel='1'):
        return self.request(BASE + QUERY, {'channelType': channel, 'deviceId': self.device_id})


def task_snapshot(client):
    """合并小程序与新版积分页的任务，按任务 ID 去重，避免同一任务重复领取。"""
    tasks = {}
    points = None
    for channel in ('1', '2'):
        response = client.query(channel)
        obj = response.get('obj') or {}
        if response.get('success') is not True or not isinstance(obj.get('taskTitleLevels'), list):
            return response if response.get('success') is not True else {'success': False}
        points = obj.get('totalPoint')
        for task in obj['taskTitleLevels']:
            if task.get('taskId'):
                tasks.setdefault(task['taskId'], task)
    return {'success': True, 'obj': {'totalPoint': points, 'taskTitleLevels': list(tasks.values())}}


def sign_v2(client):
    before = client.request(BASE + TODAY, {})
    if before.get('success') is not True:
        return {'status': 'FAILED'}
    flag = (before.get('obj') or {}).get('signed')
    if flag is True:
        return {'status': 'ALREADY', 'points': 0}
    if flag is not False:
        return {'status': 'FAILED'}
    reply = client.request(BASE + NEW_SIGN, {'tab': 2})
    after = client.request(BASE + TODAY, {})
    obj = reply.get('obj') or {}
    good = reply.get('success') is True and obj.get('signed') is True and after.get('success') is True and (after.get('obj') or {}).get('signed') is True
    products = (obj.get('award') or {}).get('productDTOList') or []
    return {'status': 'COMPLETED' if good else 'FAILED', 'days': obj.get('dayCount'),
            'points': obj.get('awardNum', 0) if good and obj.get('awardType') == 'SFP' else 0,
            'rewards': [{k: p[k] for k in ('productName', 'productType', 'amount', 'effectiveDate', 'expirationDate') if k in p}
                        for p in products if isinstance(p, dict)]}


def quiet_call(function):
    # 上游日志解析字段与当前响应可能不一致；执行结果只取 HTTP 回执。
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        try:
            function()
        except (KeyError, TypeError, AttributeError):
            pass


def run(upstream, client):
    before = task_snapshot(client)
    if before.get('success') is not True or not isinstance(before.get('obj', {}).get('taskTitleLevels'), list):
        error = str(before.get('errorMessage', ''))
        return {'status': 'LOGIN' if str(before.get('errorCode')) == '100111' or re.search('未登录|登录失效|重新登录|用户信息失效', error) else 'FAILED',
                'stage': '读取任务', 'code': before.get('errorCode'), 'http_status': before.get('http_status')}
    start = before['obj']
    worker = upstream.RUN.__new__(upstream.RUN)
    worker.do_request = client.request
    worker.get_deviceId = lambda *args, **kwargs: client.device_id
    quiet_call(worker.sign)
    signed = client.last.get(SIGN, {})
    obj = signed.get('obj') or {}
    sign_flag = obj.get('hasFinishSign')
    sign_ok = signed.get('success') is True and isinstance(obj, dict) and sign_flag in (0, 1)
    sign_result = {'status': ('ALREADY' if sign_flag == 1 else 'COMPLETED') if sign_ok else 'FAILED',
                   'days': obj.get('countDay'),
                   'packages': [{k: p[k] for k in ('packetName', 'commodityName', 'invalidDate') if k in p}
                                for p in obj.get('integralTaskSignPackageVOList', []) if isinstance(p, dict)]}
    new_sign = sign_v2(client) if sign_ok else {'status': 'FAILED'}
    tasks = start['taskTitleLevels']
    rows, skipped = [], []
    # 首次查询失败即停止；签到失败也不继续执行任务。
    if sign_ok:
        selected = [t for t in tasks if eligible(t)]
        if len(selected) > 20:
            return {'status': 'PARTIAL', 'sign': sign_result, 'reason': '每日任务数量超出当前执行上限'}
        for task in selected:
            row = {'title': task['title'], 'points': task.get('point', task.get('awardIntegral')),
                   'before': task.get('status'), 'status': 'ALREADY' if task.get('status') == 3 else 'PENDING'}
            rows.append(row)
            if task.get('status') == 3:
                continue
            if task.get('status') not in (1, 2):
                row['status'] = 'FAILED'
                continue
            for attr, key in (('taskId', 'taskId'), ('taskCode', 'taskCode'), ('strategyId', 'strategyId'), ('title', 'title')):
                setattr(worker, attr, task[key])
            if task['status'] == 2:
                quiet_call(worker.doTask)
                finish = client.last.get(FINISH, {})
                row['finish_success'] = finish.get('success') is True
                if not row['finish_success']:
                    row['status'] = 'FAILED'
                    row['code'] = finish.get('errorCode')
                    continue
                time.sleep(2)
            quiet_call(worker.receiveTask)
            reward = client.last.get(REWARD, {})
            row['reward_success'] = reward.get('success') is True
            row['status'] = 'REQUESTED' if row['reward_success'] else 'FAILED'
            row['code'] = reward.get('errorCode')
            time.sleep(1)
    skipped = [{'title': t.get('title'), 'period': t.get('taskPeriod'), 'action_type': t.get('actionType')}
               for t in tasks if not eligible(t)]
    after = task_snapshot(client)
    final_obj = after.get('obj') or {}
    final_tasks = {t['taskId']: t for t in final_obj.get('taskTitleLevels', []) if t.get('taskId')}
    selected = [t for t in tasks if eligible(t)]
    for task, row in zip(selected, rows):
        final = final_tasks.get(task['taskId'], {})
        row['after'] = final.get('status')
        if row['status'] == 'REQUESTED':
            row['status'] = 'COMPLETED' if after.get('success') is True and final.get('status') == 3 else 'FAILED'
    points_before, points_after = start.get('totalPoint'), final_obj.get('totalPoint')
    numeric = type(points_before) in (int, float) and type(points_after) in (int, float)
    expected = sum(r['points'] for r in rows if r['status'] == 'COMPLETED' and type(r['points']) in (int, float))
    sign_points = 0
    if sign_result['status'] == 'COMPLETED':
        for package in sign_result['packages']:
            match = re.fullmatch(r'(\d+)积分', package.get('packetName', ''))
            if match:
                sign_points += int(match.group(1))
    expected += sign_points
    new_points = new_sign.get('points', 0)
    if type(new_points) in (int, float):
        expected += new_points
    points_verified = numeric and points_after - points_before >= expected
    failed = not sign_ok or new_sign['status'] == 'FAILED' or after.get('success') is not True or not points_verified or any(r['status'] == 'FAILED' for r in rows)
    changed = sign_result['status'] == 'COMPLETED' or new_sign['status'] == 'COMPLETED' or any(r['status'] == 'COMPLETED' for r in rows)
    status = ('PARTIAL' if sign_ok else 'FAILED') if failed else ('COMPLETED' if changed else 'ALREADY')
    return {'status': status, 'sign': sign_result, 'new_sign': new_sign, 'tasks': rows, 'skipped': skipped,
            'points_before': points_before, 'points_after': points_after,
            'points_delta': points_after - points_before if numeric else None,
            'expected_points_gain': expected,
            'points_verified': points_verified,
            'scope': '两个签到入口及每日、每周、每月点击浏览积分任务；不领生活特权券，不执行采蜜、会员日、关注、资料修改、寄件或积分消耗任务'}


def main():
    os.umask(0o077)
    try:
        auth = json.loads(os.environ['SF_AUTH'])
        client = Client(auth)
        renewed = False
        if os.environ.get('SF_YYB_CONFIG'):
            before = task_snapshot(client)
            if str(before.get('errorCode')) == '100111' or re.search('未登录|登录失效|重新登录|用户信息失效', str(before.get('errorMessage', ''))):
                settings = json.loads(Path(os.environ['SF_YYB_CONFIG']).read_text())
                auth = sf_login.refresh(auth, settings)
                client = Client(auth)
                checked = task_snapshot(client)
                if checked.get('success') is not True:
                    raise sf_login.LoginError('新登录会话未通过官方任务查询，未保存')
                sf_login.persist(auth, settings['auth_file'])
                renewed = True
        result = run(load_upstream(Path(sys.argv[1]).resolve()), client)
        result['login_refreshed'] = renewed
    except sf_login.LoginError as exc:
        result = {'status': 'LOGIN', 'reason': str(exc)}
    except (ValueError, KeyError, TypeError, OSError):
        result = {'status': 'FAILED', 'reason': '配置、运行环境或接口格式异常'}
    folder = ROOT / '.runtime/reports' / datetime.now(ZoneInfo('Asia/Shanghai')).strftime('sf-%Y%m%d-%H%M%S-%f')
    folder.mkdir(mode=0o700, parents=True)
    (folder / 'verified.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print('SF COMPLETED\nSF FAILED' if result['status'] == 'PARTIAL' else 'SF ' + result['status'])
    return 0 if result['status'] in ('COMPLETED', 'ALREADY') else 1


if __name__ == '__main__':
    sys.exit(main())
