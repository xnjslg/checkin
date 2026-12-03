"""复用固定版百度任务入口，以官方成长流水核验网页签到并单列待领取奖励。"""

from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]


def verified_status(result, reward):
    # 上游将部分模糊错误文字视为已签到，必须另有今天的官方流水。
    if reward is None or reward <= 0:
        return 'FAILED'
    if result.status == 'fail':
        return 'FAILED'
    return 'ALREADY' if result.web_signin.startswith('今日已签到') else 'COMPLETED'


def main():
    spec = importlib.util.spec_from_file_location('baidu_upstream', sys.argv[1])
    upstream = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = upstream
    spec.loader.exec_module(upstream)
    session = requests.Session()
    session.trust_env = False
    client = upstream.BaiduPan(os.environ['BAIDU_COOKIE'],
                              device_id=os.getenv('BAIDU_DEVICE_ID', ''), session=session)
    before = client.get_user_info()
    result = client.run()
    # 清除上游缓存，独立回读实际签到后的官方成长流水。
    client._growth_history_pages.clear()
    reward, warning = client.get_today_web_sign_growth()
    after = client.get_user_info()
    status = verified_status(result, reward)
    report = {'status': status, 'web_signin': result.web_signin,
              'web_reward_verified': reward, 'answer': result.answer,
              'app_signin': result.app_signin or '未配置真实 APP 设备凭据',
              'level': after.level, 'growth_before': before.growth,
              'growth_after': after.growth, 'verification_warning': warning}
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    folder = ROOT / '.runtime/reports' / ('baidu-' + now.strftime('%Y%m%d'))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = folder / (now.strftime('%H%M%S') + '.json')
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False))
    print('BAIDU ' + status)
    return 0 if status in ('ALREADY', 'COMPLETED') else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (requests.RequestException, ValueError, KeyError) as exc:
        print('BAIDU FAILED')
        print('接口未返回可核验结果：' + type(exc).__name__)
        raise SystemExit(1)
