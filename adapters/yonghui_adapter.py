"""执行永辉签到并核对奖励入口，使用官方新版会话及请求签名。"""
import argparse
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import time
from zoneinfo import ZoneInfo

import requests

import yonghui_login as yh

ROOT = Path(__file__).resolve().parents[1]
READS = {
    'sign_page': ('GET', 'web/coupon/credit/coupon/getcreditcouponpageinfo/v2'),
    'credit_tasks': ('POST', 'web/coupon/credit/task/queryTaskInfo'),
    'growth': ('POST', 'web/member/level/benefit/queryMemberGrowthValueProcess'),
    'growth_tasks': ('POST', 'web/member/task/listTasks'),
    'team': ('POST', 'web/coupon/credit/dividePoint/teamDetail'),
    'trial': ('GET', 'web/marketing/free/trial/issue/prize/landing/page'),
    'trial_results': ('GET', 'web/marketing/free/trial/issue/participated/detail'),
    'boost': ('POST', 'web/marketing/boostcoupon/listBoostCouponByPage'),
    'anniversary': ('GET', 'web/marketing/quick/task/loadTask'),
}
WRITES = {'sign': ('POST', 'web/coupon/signreward/sign')}


class Rewards:
    def __init__(self, state, settings, readonly=False):
        self.client = yh.Client(state)
        self.settings, self.readonly = settings, readonly
        self.private = Path(settings['session_file']).parent
        self.client.params.update(shopid=settings['shop_id'], cityid=settings['city_id'],
                                  sellerid=settings['seller_id'])
        self.client.session.headers['X-YH-Biz-Params'] = yh.encode_biz(
            f'lat=&lng=&addressId=&appid={yh.APPID}&cityid={settings["city_id"]}'
            f'&shopid={settings["shop_id"]}&sellerid={settings["seller_id"]}&area=')
        self.journal_file = self.private / 'reward-actions.json'
        self.journal = json.loads(self.journal_file.read_text()) if self.journal_file.exists() else {}

    def call(self, name, body=None, **extra):
        write = name in WRITES
        if name not in READS and not write or write and self.readonly:
            raise yh.LoginError('未授权的奖励请求')
        method, path = (WRITES if write else READS)[name]
        day = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
        key = f'{day}:{self.client.params["memberId"]}:{self.settings["shop_id"]}:{name}'
        if write and any(k.split(':', 1)[-1] == key.split(':', 1)[-1]
                         and v['state'] == 'pending' for k, v in self.journal.items()):
            raise yh.LoginError('上次签到结果未知，需核对后恢复')
        if write and key in self.journal:
            saved = self.journal[key]
            if saved['state'] == 'pending':
                raise yh.LoginError('上次签到结果未知，需核对后恢复')
            return saved['response']
        query = {**self.client.params, **extra, 'timestamp': int(time.time() * 1000)}
        body_text = json.dumps(body, ensure_ascii=False, separators=(',', ':')) if body is not None else ''
        query['sign'] = yh.sign(query, body_text)
        if write:
            self.journal[key] = {'state': 'pending'}
            yh.persist(self.journal_file, self.journal)
        try:
            r = self.client.session.request(method, yh.BASE + path, params=query,
                                            data=body_text.encode() if body is not None else None,
                                            headers={'Content-Type': 'application/json'},
                                            timeout=25, allow_redirects=False)
            if r.status_code != 200:
                raise yh.LoginError(name + ' HTTP 请求失败或发生跳转')
            response = r.json()
            if not isinstance(response, dict) or not isinstance(response.get('code'), int):
                raise yh.LoginError(name + ' 响应结构不完整')
            yh.persist(self.private / ('reward-' + name + '.json'), response)
            if write:
                self.journal[key] = {'state': 'received', 'response': response}
                yh.persist(self.journal_file, self.journal)
            return response
        except (requests.RequestException, ValueError):
            raise yh.LoginError(name + ' 请求结果无法确认') from None

    def close(self):
        self.client.close()


def summarize(name, response):
    data = response.get('data')
    row = {'feature': name, 'code': response['code']}
    # 只保存已核对的活动提示，未知服务端文本留在私有原始响应。
    message = response.get('message')
    if message in {'当前门店暂无免费试用活动', '当前首页定位门店 活动已结束',
                   '当前首页商家没有此活动', '任务已完成，请勿重复点击'}:
        row['message'] = message
    if response['code'] != 0:
        row['status'] = 'unavailable_or_failed'
    elif name == 'credit_tasks':
        row.update(status='task_requires_review' if data else 'no_tasks')
    elif name == 'growth_tasks':
        count = len((data or {}).get('subTasks') or [])
        row.update(status='task_requires_review' if count else 'no_tasks', count=count)
    elif name == 'growth':
        row['growth_value'] = (data or {}).get('currentTotalGrowthValue')
    elif name == 'team':
        row['has_activity'] = bool((data or {}).get('hasActivity'))
    elif name == 'trial_results':
        row['result_count'] = len((data or {}).get('participatedVOList') or [])
    elif name == 'sign_page':
        row['available_credit'] = (data or {}).get('availableCredit')
    elif name == 'sign':
        row['signflag'] = (data or {}).get('signflag')
        row['signcredit'] = (data or {}).get('signcredit')
    return row


def outcome(sign_response, delta, readonly=False):
    if readonly:
        return 'READONLY'
    if not sign_response or sign_response['code'] != 0:
        return 'FAILED'
    return 'COMPLETED' if delta > 0 else 'UNCONFIRMED'


def run(settings, readonly=False):
    before = yh.ensure_session(settings)
    state = json.loads(Path(settings['session_file']).read_text())
    io = Rewards(state, settings, readonly)
    shop = settings['shop_id']
    queries = [
        ('sign_page', None, {}), ('credit_tasks', {'shopId': shop}, {}),
        ('growth', {'businessCode': 'membershipSystem'}, {}),
        ('growth_tasks', {'businessCode': 'membershipSystem', 'shopId': shop,
                          'isOpenPublishNotice': False}, {}),
        ('team', {'createTeamFlag': False, 'shopId': shop}, {}),
        ('trial', None, {}), ('trial_results', None, {'fromType': 1, 'pageNum': 1}),
        ('boost', {'current': 1, 'size': 20}, {}),
        ('anniversary', None, {'activityId': 3572}),
    ]
    rows, sign_response = [], None
    try:
        for name, body, extra in queries:
            try:
                rows.append(summarize(name, io.call(name, body, **extra)))
            except yh.LoginError as exc:
                rows.append({'feature': name, 'status': 'query_failed', 'reason': str(exc)})
        if not readonly:
            try:
                sign_response = io.call('sign', {'memberId': state['params']['memberId'],
                                                'shopid': shop, 'missionid': '39'})
                rows.append(summarize('sign', sign_response))
            except yh.LoginError as exc:
                rows.append({'feature': 'sign', 'status': 'unconfirmed', 'reason': str(exc)})
        after = yh.verify(state, settings)
    finally:
        io.close()
    delta = after['credit'] - before['credit']
    status = outcome(sign_response, delta, readonly)
    report = {'date': datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(), 'status': status,
              'store': settings['shop_name'], 'credit_before': before['credit'],
              'credit_after': after['credit'], 'credit_delta': delta, 'features': rows}
    stamp = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d-%H%M%S-%f')
    yh.persist(ROOT / '.runtime/reports/yonghui' / (stamp + '.json'), report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--status', action='store_true', help='只查询，不提交签到')
    args = parser.parse_args()
    try:
        settings = json.loads(Path(os.environ['YONGHUI_CONFIG']).read_text())
        lock_file = Path(settings['session_file']).parent / 'rewards.lock'
        fd = os.open(lock_file, os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            report = run(settings, args.status)
        print(json.dumps(report, ensure_ascii=False))
        print('YONGHUI ' + report['status'])
        return 0 if report['status'] in {'COMPLETED', 'READONLY', 'UNCONFIRMED'} else 1
    except (yh.LoginError, OSError, ValueError, KeyError, TypeError):
        print('YONGHUI FAILED')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
