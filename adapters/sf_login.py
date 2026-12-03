"""通过本机 YYB 获取顺丰小程序 code，换取同一账号的新会话。"""
import json
import os
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

SF_HOST = 'mcs-mimp-web.sf-express.com'
UCMP = 'https://ucmp.sf-express.com'
APP_ID = 'wxd4185d00bf7e08ac'
PUBLIC_ID = 'gh_f9d9fca26a50'


class LoginError(Exception):
    """只携带脱敏阶段和原因，不包含请求 URL、code 或 Cookie。"""


def sf_url(url):
    parts = urlsplit(url)
    return (parts.scheme == 'https' and parts.hostname in {SF_HOST, 'ucmp.sf-express.com'}
            and parts.port in (None, 443) and not parts.username and not parts.password)


def follow_official(session, url, params=None):
    for _ in range(6):
        if not sf_url(url):
            raise LoginError('顺丰登录跳转到了未支持的地址')
        response = session.get(url, params=params, timeout=25, allow_redirects=False)
        params = None
        if response.status_code not in (301, 302, 303, 307, 308):
            response.raise_for_status()
            return response
        url = urljoin(response.url, response.headers.get('Location', ''))
    raise LoginError('顺丰登录跳转次数超限')


def cookie_values(auth):
    return {c['name']: c['value'] for c in auth.get('cookies', [])}


def refresh(old_auth, settings):
    """仅交换登录会话；不执行签到、任务或领奖。"""
    base = settings['base_url'].rstrip('/')
    parts = urlsplit(base)
    if (parts.scheme != 'http' or parts.hostname != '127.0.0.1' or parts.port != 18080
            or parts.path or parts.query or parts.fragment or parts.username or parts.password):
        raise LoginError('YYB 必须为配置的本机服务')
    old = cookie_values(old_auth)
    if not old.get('_login_mobile_') or not old_auth.get('device_id'):
        raise LoginError('缺少原账号标识或真实设备标识')
    local = requests.Session()
    local.trust_env = False
    sf = requests.Session()
    sf.trust_env = False
    sf.headers['User-Agent'] = 'Mozilla/5.0 MicroMessenger/8.0.50'
    stage = 'YYB 取码'
    try:
        response = local.post(base + '/wxapp/getCode',
                              headers={'Authorization': 'Bearer ' + settings['protocol_token']},
                              json={'ref': str(settings['ref']), 'app_id': APP_ID},
                              timeout=55, allow_redirects=False)
        response.raise_for_status()
        data = response.json()
        code = (data.get('data', {}).get('result') or {}).get('code')
        if data.get('code') != 0 or not isinstance(code, str) or not code:
            raise LoginError('YYB 未返回小程序 code，请检查扫码授权状态')
        stage = '顺丰小程序登录'
        response = sf.get(UCMP + '/wxaccess/weixin/appOnLogin',
                          params={'code': code, 'publicId': PUBLIC_ID}, timeout=25,
                          allow_redirects=False)
        response.raise_for_status()
        login = response.json()
        if not login.get('sessionId') or not login.get('openid'):
            raise LoginError('顺丰未返回有效登录会话')
        stage = '顺丰积分页换取 Cookie'
        business = {'path': '/up-member/newPoints', 'linkCode': 'SFAC20230803190840424',
                    'supportShare': 'YES', 'subCategoryCode': '1', 'from': 'mypoint', 'categoryCode': '1'}
        follow_official(sf, UCMP + '/wechat-act/weixin/activity/sfnewactivity',
                        {'bizCode': json.dumps(business, ensure_ascii=False), 'regSource': 'mypoint',
                         'wxapp-version': 'V17.49', 'suuid': login['sessionId']})
        # 按 Cookie 实际域选择；只保存顺丰积分页可接收的 Cookie。
        cookies = {c.name: c.value for c in sf.cookies
                   if c.domain.lstrip('.') in {SF_HOST, 'sf-express.com'}}
        if cookies.get('sessionId') and not all(cookies.get(k) for k in ('_login_mobile_', '_login_user_id_')):
            follow_official(sf, 'https://' + SF_HOST + '/mcs-mimp/app/index.html')
            cookies = {c.name: c.value for c in sf.cookies
                       if c.domain.lstrip('.') in {SF_HOST, 'sf-express.com'}}
        if not all(cookies.get(k) for k in ('sessionId', '_login_mobile_', '_login_user_id_')):
            raise LoginError('顺丰 Cookie 不完整，需确认微信已绑定顺丰账号')
        if cookies['_login_mobile_'] != old['_login_mobile_']:
            raise LoginError('扫码账号与原顺丰手机号不一致，未替换凭据')
        return {**old_auth, 'cookies': [{'name': k, 'value': v, 'domain': SF_HOST}
                                      for k, v in cookies.items()]}
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        raise LoginError(stage + '失败，凭据未替换') from None
    finally:
        local.close()
        sf.close()


def persist(auth, path):
    """成功回查账号状态后原子保存会话，并保留其它功能配置。"""
    path = Path(path)
    data = json.loads(path.read_text())
    data['SF_AUTH'] = json.dumps(auth, ensure_ascii=False)
    temporary = path.with_suffix(path.suffix + '.tmp')
    fd = os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as output:
        output.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    os.replace(temporary, path)
