"""移动云盘额外任务：真实临时文件、分享和指定收件人的月度邮件；保留回执与清理清单。"""
import ast
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import time
from urllib.parse import urlparse
import uuid
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

import requests
from caiyun_adapter import CloudError, ROOT


def save_private(path, data):
    temporary = path.with_suffix('.tmp')
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(temporary, path)


def check(data):
    if not isinstance(data, dict):
        raise CloudError('业务请求未成功')
    if data.get('success') is False:
        raise CloudError('业务请求失败，业务码 ' + str(data.get('code')))
    code = data.get('code')
    if code is None and data.get('success') is not True:
        raise CloudError('业务响应缺少成功状态')
    if code is not None and str(code) not in ('0', '0000', 'S_OK'):
        raise CloudError('业务码 ' + str(code))
    inner = (data.get('data') or {}).get('result') or {}
    if isinstance(inner, dict) and str(inner.get('resultCode', '0')) not in ('0', '0000'):
        raise CloudError('业务结果码 ' + str(inner.get('resultCode')))
    return data


def task_summary(t):
    return {k: t.get(k) for k in ('id', 'state', 'currstep', 'process', 'currDay')}


def finished(t):
    return t.get('state') == 'FINISH' or (t.get('id') == 434 and any(
        (t.get('button') or {}).get(channel, {}).get('text') in ('已完成', '今日已完成')
        for channel in ('app', 'out')))


class Extras:
    def __init__(self, client):
        self.c = client
        self.path = ROOT / 'secrets/caiyun-actions-private.json'
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {'files': [], 'links': [], 'runs': {}}
        self.now = datetime.now(ZoneInfo('Asia/Shanghai'))
        self.results = {}

    def persist(self):
        save_private(self.path, self.state)

    def headers(self):
        return {'Authorization': self.c.auth, 'Content-Type': 'application/json',
                'x-yun-api-version': 'v1', 'x-yun-app-channel': '10000023',
                'x-huawei-channelSrc': '10000023', 'x-yun-op-type': '1',
                'x-yun-client-info': '||9|12.5.4|Chrome|143.0.7499.146|||Linux||zh-CN|||||',
                'Origin': 'https://yun.139.com', 'Referer': 'https://yun.139.com/'}

    def cloud(self, path, body):
        return check(self.c.request('POST', 'https://personal-kd-njs.yun.139.com' + path,
                                    headers=self.headers(), json=body))

    def table(self, market='sign_in_3'):
        rows = self.c.api('signin/task/taskListV3', method='POST', json={
            'marketname': market, 'client': 0, 'clientVersion': '13.2.5'})
        if not isinstance(rows, list):
            raise CloudError('任务列表格式异常')
        return {t['id']: t for t in rows}

    def upload(self):
        name = 'checkin-task-' + uuid.uuid4().hex + '.txt'
        content = ('Temporary checkin task file. No personal content.\n' + uuid.uuid4().hex).encode()
        digest = hashlib.sha256(content).hexdigest()
        size = len(content)
        part = {'partNumber': 1, 'partSize': size, 'start': 0, 'end': size - 1,
                'parallelHashCtx': {'partOffset': 0}}
        data = self.cloud('/hcy/file/create', {'parentFileId': '/', 'name': name, 'type': 'file',
            'size': size, 'fileRenameMode': 'auto_rename', 'contentHash': digest,
            'contentHashAlgorithm': 'SHA256', 'contentType': 'text/plain',
            'parallelUpload': False, 'partInfos': [part]})['data']
        file_id = data.get('fileId')
        if not file_id:
            raise CloudError('创建响应缺少文件标识')
        self.state['files'].append(file_id)
        self.persist()
        if not (data.get('exist') or data.get('rapidUpload')):
            urls = [p.get('uploadUrl') for p in data.get('partInfos', []) if p.get('uploadUrl')]
            if not urls:
                info = self.cloud('/hcy/file/getUploadUrl', {'fileId': file_id,
                    'uploadId': data['uploadId'], 'partInfos': [part]})['data']
                urls = [info.get('uploadUrl')] + [p.get('uploadUrl') for p in info.get('partInfos', [])]
                urls = [u for u in urls if u]
            if not urls or urlparse(urls[0]).scheme != 'https':
                raise CloudError('缺少有效的 HTTPS 上传地址')
            # 预签名对象上传不携带云盘 Cookie/Authorization，也不自动重试。
            with requests.Session() as session:
                session.trust_env = False
                response = session.put(urls[0], data=content, headers={'Content-Type': 'application/octet-stream'},
                                       timeout=30, allow_redirects=False)
            if not 200 <= response.status_code < 300:
                raise CloudError('文件内容上传 HTTP ' + str(response.status_code))
            self.cloud('/hcy/file/complete', {'fileId': file_id, 'uploadId': data['uploadId'],
                'contentHash': digest, 'contentHashAlgorithm': 'SHA256'})
        month = self.now.strftime('%Y-%m')
        counts = self.state.setdefault('upload_counts', {})
        counts[month] = counts.get(month, 0) + 1
        self.persist()
        return file_id, name

    def share_request(self, operation, payload):
        headers = self.headers() | {'x-yun-module-type': '100', 'x-yun-svc-type': '1',
            'x-SvcType': '1', 'x-yun-channel-source': '10000023', 'CMS-DEVICE': 'default',
            'jwtToken': self.c.tokens['m.mcloud.139.com'], 'Referer': 'https://yun.139.com/shareweb/'}
        return check(self.c.request('POST', 'https://yun.139.com/orchestration/personalCloud-rebuild/outlink/v1.0/'
            + operation, headers=headers, json=payload))

    def share(self):
        file_id, name = self.upload()
        result = self.share_request('getOutLink', {'getOutLinkReq': {'subLinkType': 0, 'encrypt': 0,
            'coIDLst': [file_id], 'caIDLst': [], 'pubType': 1, 'dedicatedName': name,
            'periodUnit': 1, 'viewerLst': [], 'extInfo': {'isWatermark': 0, 'shareChannel': '3001'},
            'commonAccountInfo': {'account': self.c.phone, 'accountType': 1}}})
        links = [r['linkID'] for r in result.get('data', {}).get('getOutLinkRes', {}).get('getOutLinkResSet', []) if r.get('linkID')]
        if not links:
            raise CloudError('分享未返回可核验及撤销的链接标识')
        self.state['links'].extend(links)
        self.persist()

    def register(self, task_id):
        # 仅在真实行为后登记任务；不伪造设备认证或备份状态。
        device = os.environ.get('CAIYUN_DEVICE_ID')
        if device:
            self.c.api('signin/page/doTaskPost', method='POST', json={
                'client': 'app', 'deviceId': device, 'taskId': task_id})
        for key in ('task', 'sendcloud', 'nda', 'click'):
            self.c.api('signin/task/click', params={'key': key, 'id': task_id})

    def file_task(self, task_id):
        before = self.table().get(task_id)
        if not before:
            raise CloudError('当前官方任务不存在')
        if finished(before):
            return {'status': 'already', 'task': task_summary(before)}
        period = self.now.strftime('%Y-%m' if task_id == 522 else '%Y-%m-%d')
        key = f'{task_id}:{period}'
        if key in self.state['runs']:
            previous = self.state['runs'][key]
            if task_id == 434 and previous.get('uploads', 0) > 0:
                # 官方前置步骤推进后，允许一次新的真实分享；未知响应不自动重做。
                if not previous.get('second_action_started') and before.get('currstep', 0) > previous.get('before', {}).get('currstep', 0):
                    previous['second_action_started'] = True
                    self.persist()
                    self.share()
                    previous['uploads'] += 1
                    self.persist()
                self.register(task_id)
                time.sleep(2)
                current = self.table().get(task_id, {})
                result = previous | {'status': 'completed' if finished(current) else 'pending', 'after': task_summary(current)}
                self.state['runs'][key] = result
                self.persist()
                return result
            previous_start = int(previous.get('before', {}).get('process') or 0)
            if task_id != 522 or previous.get('status') != 'pending' or not previous.get('uploads') or int(before.get('process') or 0) <= previous_start:
                return {'status': 'pending', 'reason': '本周期已尝试，先核验未确认结果，避免重复真实动作', 'task': task_summary(before)}
            self.state.setdefault('confirmed_batches', []).append({'key': key, **previous})
        self.state['runs'][key] = {'status': 'started'}
        self.persist()
        count = 0
        current = before
        # 首批仅上传 1 个，官方计数增长后才按 20 个一批补足。
        for batch in range(6 if task_id == 522 else 1):
            number = min(1 if batch == 0 else 20, 100 - int(current.get('process') or 0)) if task_id == 522 else 1
            if task_id == 522:
                number = min(number, 105 - self.state.get('upload_counts', {}).get(self.now.strftime('%Y-%m'), 0))
            if number <= 0:
                break
            for _ in range(number):
                self.share() if task_id == 434 else self.upload()
                count += 1
            self.register(task_id)
            for _ in range(3):
                time.sleep(4)
                after = self.table().get(task_id)
                if not after:
                    raise CloudError('执行后任务缺失，结果待确认')
                if finished(after) or int(after.get('process') or 0) >= int(current.get('process') or 0) + number:
                    break
            if finished(after) or task_id != 522 or int(after.get('process') or 0) < int(current.get('process') or 0) + number:
                current = after
                break
            current = after
        result = {'status': 'completed' if finished(current) else 'pending', 'uploads': count,
                  'before': task_summary(before), 'after': task_summary(current)}
        self.state['runs'][key] = result
        self.persist()
        return result

    def cleanup(self):
        if self.state['links']:
            self.share_request('delOutLink', {'delOutLinkReq': {'linkIDs': self.state['links'],
                'commonAccountInfo': {'account': self.c.phone, 'accountType': 1}}})
            self.state['links'] = []
            self.persist()
        count = len(self.state['files'])
        if count:
            self.cloud('/hcy/recyclebin/batchTrash', {'fileIds': self.state['files']})
            self.state['files'] = []
            self.persist()
        return {'status': 'completed', 'temporary_files_moved_to_recyclebin': count}

    def wx(self):
        base = 'https://caiyun.feixin.10086.cn/market/playoffic/'
        headers = {'jwtToken': self.c.tokens['m.mcloud.139.com']}
        data = check(self.c.request('GET', base + 'drawInfo', headers=headers))
        count = data.get('result', {}).get('surplusNumber')
        if str(count) != '50':
            return {'status': 'skipped', 'reason': '未确认当天第一次免费机会', 'remaining': count}
        key = 'wx:' + self.now.strftime('%Y-%m-%d')
        if key in self.state['runs']:
            return {'status': 'pending', 'reason': '今日已提交，避免重复抽奖'}
        self.state['runs'][key] = {'status': 'started'}
        self.persist()
        result = check(self.c.request('GET', base + 'draw', headers=headers))
        after = check(self.c.request('GET', base + 'drawInfo', headers=headers))
        remaining = after.get('result', {}).get('surplusNumber')
        return {'status': 'completed' if str(remaining) == '49' else 'pending',
                'remaining': remaining, 'prize': (result.get('result') or {}).get('prizeName')}

    def mail_request(self, url, xml, headers):
        response = self.c.session.post(url, data=xml.encode(), headers=headers, timeout=25, allow_redirects=False)
        if response.status_code != 200:
            raise CloudError('邮箱 HTTP ' + str(response.status_code))
        try:
            data = response.json()
        except ValueError:
            try:
                data = ast.literal_eval(response.text)
            except (SyntaxError, ValueError):
                raise CloudError('邮箱响应格式无法确认') from None
        if not isinstance(data, dict) or data.get('code') != 'S_OK':
            raise CloudError('邮箱业务码 ' + str(data.get('code') if isinstance(data, dict) else None))
        return data

    def mail(self):
        recipient = os.environ.get('CAIYUN_MAIL_TO', '')
        if (not recipient or recipient != os.environ.get('CAIYUN_MAIL_APPROVED_TO')
                or any(c in recipient for c in '\r\n,;') or recipient.count('@') != 1):
            raise CloudError('收件地址须通过 CAIYUN_MAIL_TO 与 CAIYUN_MAIL_APPROVED_TO 一致确认')
        before = self.table('newsign_139mail').get(1004)
        if not before:
            raise CloudError('当前无发邮件任务')
        if finished(before):
            return {'status': 'already', 'task': task_summary(before)}
        key = 'mail:' + self.now.strftime('%Y-%m')
        if key in self.state['runs']:
            return {'status': 'pending', 'reason': '本月已尝试发送，回执保留，避免重复发信'}
        # 先登记任务，再使用独立邮箱 SSO 登录。尚未发信时的登录失败不占去重记录。
        self.c.api('signin/task/click', params={'key': 'task', 'id': 1004}, market='newsign_139mail')
        sso = check(self.c.request('POST', 'https://orches.yun.139.com/orchestration/auth-rebuild/token/v1.0/querySpecToken',
            headers={'Authorization': self.c.auth, 'Main-Authorization': self.c.auth},
            json={'account': self.c.phone, 'toSourceId': '001003'}))
        token = (sso.get('data') or {}).get('token')
        if not token:
            raise CloudError('邮箱 SSO 票据为空')
        xml = ('<?xml version="1.0" encoding="utf-8"?><object><string name="clientId">10805</string>'
               '<string name="version">9</string><string name="loginType">7</string>'
               '<string name="token">' + escape(token) + '</string><string name="eMode">1</string></object>')
        login = self.mail_request('https://mail.10086.cn/login/inlogin.action', xml, {'Content-Type': 'application/xml'})
        session = login.get('var') or {}
        if not session.get('sid') or not session.get('rmkey'):
            raise CloudError('邮箱会话缺少 SID/RMKEY')
        base = 'https://appmail.mail.10086.cn'
        headers = {'Content-Type': 'text/xml', 'Cookie': 'RMKEY=' + session['rmkey'], 'Referer': base + '/'}
        from urllib.parse import urlencode
        endpoint = base + '/RmWeb/mail?' + urlencode({'func': 'mbox:compose', 'categroyId': '103000000',
            'sid': session['sid'], 'comefrom': '5', 'cguid': uuid.uuid4().hex})
        fields = {'to': recipient, 'cc': '', 'bcc': '', 'subject': '移动云盘月度任务测试',
                  'content': '这是一封经账号本人授权发送的移动云盘任务测试邮件，无需回复。',
                  'account': '"' + self.c.phone + '"<' + self.c.phone + '@139.com>'}
        xml = '<object><object name="attrs">' + ''.join(
            '<string name="' + k + '">' + escape(v) + '</string>' for k, v in fields.items())
        for k, v in {'showOneRcpt': 0, 'isHtml': 0, 'priority': 3, 'requestReadReceipt': 0,
                     'saveSentCopy': 1, 'inlineResources': 0, 'scheduleDate': 0, 'normalizeRfc822': 0}.items():
            xml += f'<int name="{k}">{v}</int>'
        xml += '</object><string name="action">deliver</string><int name="returnInfo">1</int></object>'
        self.state['runs'][key] = {'status': 'sending', 'recipient': recipient}
        self.persist()
        receipt = self.mail_request(endpoint, xml, headers)
        if not (receipt.get('var') or {}).get('tid'):
            raise CloudError('发信缺少投递编号，结果不确定，不自动重发')
        self.state['runs'][key] = {'status': 'sent', 'receipt': receipt, 'recipient': recipient}
        self.persist()
        endpoint = base + '/mw2/file/disk?' + urlencode({'func': 'disk:mailReportToMQ',
            'sid': session['sid'], 'comefrom': '54', 'cguid': uuid.uuid4().hex})
        self.mail_request(endpoint, '<object><int name="actionType">1002</int><int name="clientType">3</int>'
            '<string name="clientVersion">web</string><string name="channel"></string></object>', headers)
        after = self.table('newsign_139mail').get(1004, {})
        return {'status': 'completed' if finished(after) else 'pending', 'email_sent': True,
                'recipient': recipient, 'before': task_summary(before), 'after': task_summary(after)}

    def claim(self):
        device = os.environ.get('CAIYUN_DEVICE_ID', '')
        if not device:
            raise CloudError('缺少官方浏览器 SDK 签发的设备凭据，奖励暂存待领取')
        info = self.c.info()
        start = info.get('total')
        count = 0
        for reward in info.get('receiveList') or []:
            if reward.get('cloudType') != 0 or not reward.get('recordId'):
                continue
            rid = reward['recordId']
            key = 'claim:' + str(rid)
            if key in self.state['runs']:
                continue
            previous_balance = self.c.info().get('total')
            self.state['runs'][key] = {'status': 'started'}
            self.persist()
            ack = self.c.api('signin/page/receiveV3', method='POST', json={
                'client': 'app', 'cloudId': rid, 'cloudType': 0, 'deviceId': device})
            current = self.c.info()
            still_pending = any(x.get('recordId') == rid for x in current.get('receiveList') or [])
            if not isinstance(ack, dict) or type(ack.get('receive')) is not int or ack['receive'] < 0 or still_pending:
                raise CloudError('领取后回执或待领取记录未确认，不自动重试')
            if type(ack.get('total')) is not int or type(previous_balance) is not int or ack['total'] < previous_balance + ack['receive'] or current.get('total', -1) < ack['total']:
                raise CloudError('奖励回执与官方余额未对齐')
            self.state['runs'][key] = {'status': 'completed', 'received': ack['receive']}
            self.persist()
            count += 1
        after = self.c.info()
        return {'status': ('completed' if count else 'already') if after.get('toReceive') == 0 else 'pending',
                'claims': count, 'before_balance': start, 'after_balance': after.get('total'),
                'credited': after.get('total', start) - start, 'pending': after.get('toReceive')}

    def shake(self):
        base = 'https://gp.mcloud.139.com/market/shake-server/shake/'
        headers = {'jwtToken': self.c.tokens['m.mcloud.139.com'],
                   'Origin': 'https://gp.mcloud.139.com', 'Referer': 'https://gp.mcloud.139.com/'}
        check(self.c.request('POST', base + 'fragmentPack', headers=headers, json={}))
        before = self.c.info()['total']
        draws = []
        for number in range(3):
            key = f'shake:{self.now:%Y-%m-%d}:{number}'
            if key in self.state['runs']:
                previous = self.state['runs'][key]
                if previous.get('status') != 'completed' or previous.get('spent', 0) > 0:
                    return {'status': 'pending', 'reason': '已有未确认抽奖或扣豆记录，不继续提交'}
                if previous.get('stop_reason'):
                    break
                continue
            balance = self.c.info()['total']
            self.state['runs'][key] = {'status': 'started'}
            self.persist()
            reply = check(self.c.request('POST', base + 'shakeIt', headers=headers, json={'flag': 2}))
            save_private(ROOT / f'secrets/caiyun-shake-{self.now:%Y%m%d}-{number}-private.json', reply)
            result = reply.get('result')
            if not isinstance(result, dict):
                raise CloudError('抽抽乐回执缺少结果，未重试')
            after = self.c.info()['total']
            prize = result.get('shakePrizeconfig') or {}
            fragment = prize.get('fragment')
            kind = 'fragment' if isinstance(fragment, int) and fragment > 0 else ('whole' if fragment == 0 else 'unknown')
            row = {'status': 'completed', 'name': prize.get('name'), 'kind': kind,
                   'spent': max(0, balance - after), 'before_balance': balance, 'after_balance': after}
            if not prize or result.get('shakeRecommend'):
                row['stop_reason'] = '返回内容推荐或未返回奖品，不执行转存推荐'
            self.state['runs'][key] = row
            self.persist()
            draws.append(row)
            if row['spent'] > 0 or row.get('stop_reason'):
                break
            time.sleep(1.5)
        fragments = check(self.c.request('POST', base + 'fragmentPack', headers=headers, json={}))
        progress = []
        for item in fragments.get('result') or []:
            if item.get('fragmentNum', 0) > 0:
                p = item.get('shakePrizeconfig') or {}
                progress.append({'name': p.get('name'), 'have': item['fragmentNum'], 'need': p.get('fragment')})
        return {'status': 'completed' if draws else 'already', 'draws': draws,
                'before_balance': before, 'after_balance': self.c.info()['total'], 'fragments': progress}

    def run(self, names):
        actions = {'upload': lambda: self.file_task(106), 'share': lambda: self.file_task(434),
                   'monthly_upload': lambda: self.file_task(522), 'wechat_draw': self.wx, 'mail': self.mail,
                   'claim': self.claim, 'shake': self.shake}
        for name in names:
            try:
                if name not in actions:
                    raise CloudError('该动作尚未具备执行条件')
                self.results[name] = actions[name]()
            except Exception as exc:
                self.results[name] = {'status': 'failed', 'error': str(exc) if isinstance(exc, CloudError) else type(exc).__name__}
        try:
            self.results['cleanup'] = self.cleanup()
        except Exception as exc:
            self.results['cleanup'] = {'status': 'failed', 'error': str(exc) if isinstance(exc, CloudError) else type(exc).__name__}
        return self.results
