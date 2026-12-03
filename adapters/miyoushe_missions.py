"""按官方任务定义执行米游币日常任务，并回读奖励状态。

阅读、点赞、分享协议参考 MiyoQian 的 MIT 许可实现：
https://github.com/Marchen-orz/MiyoQian/tree/33a42564dfaa1a36bfd711575279435b17d368d7/miyouqian
"""
import hashlib
import random
import string
import time

BASE = 'https://bbs-api.miyoushe.com'
VERSION = '2.106.2'
SALT = 'f70f2a3fb531ea0960674df467b5ee4c'
# 只处理已确认的日常任务，阈值变化时保留失败信息，避免扩大动作次数。
TASKS = ((59, 'view_post_0', 'read', 3), (60, 'post_up_0', 'like', 5),
         (61, 'share_post_0', 'share', 1))


def headers(up, auth):
    result = up.mi_app_headers(auth, '')
    stamp = str(int(time.time()))
    nonce = ''.join(random.sample(string.ascii_lowercase + string.digits, 6))
    digest = hashlib.md5(f'salt={SALT}&t={stamp}&r={nonce}'.encode()).hexdigest()
    result.update({'DS': f'{stamp},{nonce},{digest}', 'x-rpc-app_version': VERSION})
    return result


def failure(code):
    return 'LOGIN' if code == -100 else 'FAILED'


def run(up, auth, request, points):
    before = points(up, auth)
    report = {'before': before, 'missions': [], 'status': 'ALREADY'}
    if before.get('retcode') != 0:
        report['status'] = failure(before.get('retcode'))
        return report
    definitions = request(up, 'GET', BASE + '/apihub/wapi/getMissions',
                          headers={'User-Agent': up.MI_UA, 'Cookie': auth['web_cookie'],
                                   'Referer': 'https://webstatic.mihoyo.com/'},
                          params={'point_sn': 'myb'})
    available = (definitions.get('data') or {}).get('missions')
    if definitions.get('retcode') != 0 or not isinstance(available, list):
        report.update(status=failure(definitions.get('retcode')), reason='无法读取官方任务定义')
        return report
    available = {m['id']: m for m in available if isinstance(m, dict) and 'id' in m}
    states = {s['mission_id']: s for s in before.get('states', [])}
    pending = []
    for mid, key, kind, cap in TASKS:
        row = {'mission_id': mid, 'kind': kind, 'actions': []}
        report['missions'].append(row)
        mission = available.get(mid)
        if not mission:
            row['status'] = 'UNAVAILABLE'
            continue
        row['name'] = mission.get('name')
        state = states.get(mid, {})
        if state.get('is_get_award') is True:
            row['status'] = 'ALREADY'
            continue
        threshold = mission.get('threshold')
        done = state.get('happened_times', 0)
        if (mission.get('mission_key') != key or mission.get('is_auto_send_award') is not True
                or type(threshold) is not int or not 1 <= threshold <= cap
                or type(done) is not int or done < 0):
            row.update(status='FAILED', reason='任务规则发生变化，需要核对')
            report['status'] = 'FAILED'
            return report
        row['remaining'] = max(0, threshold - done)
        pending.append(row)
    if not pending:
        report['after'] = before
        return report

    posts = []
    if any(row['remaining'] for row in pending):
        response = request(up, 'GET', BASE + '/post/api/getForumPostList', headers=headers(up, auth),
                           params={'forum_id': 26, 'is_good': 'false', 'is_hot': 'false',
                                   'page_size': 20, 'sort_type': 1})
        if response.get('retcode') != 0:
            report.update(status=failure(response.get('retcode')), reason='无法读取帖子列表')
            return report
        seen = set()
        for item in (response.get('data') or {}).get('list', []):
            post = item.get('post') or {}
            pid = str(post.get('post_id') or '')
            if not pid.isdigit() or pid in seen:
                continue
            seen.add(pid)
            posts.append({'id': pid, 'unliked': (item.get('self_operation') or {}).get('attitude') == 0})

    stopped = False
    for row in pending:
        candidates = [p for p in posts if row['kind'] != 'like' or p['unliked']]
        if len(candidates) < row['remaining']:
            row.update(status='FAILED', reason='可用帖子不足')
            stopped = True
            break
        for post in candidates[:row['remaining']]:
            kind, pid = row['kind'], post['id']
            common = {'headers': headers(up, auth)}
            if kind == 'read':
                response = request(up, 'GET', BASE + '/post/api/getPostFull',
                                   params={'post_id': pid}, **common)
            elif kind == 'like':
                response = request(up, 'POST', BASE + '/post/api/post/upvote',
                                   json={'post_id': pid, 'gids': '2', 'is_cancel': False}, **common)
            else:
                response = request(up, 'GET', BASE + '/apihub/api/getShareConf',
                                   params={'entity_id': pid, 'entity_type': 1}, **common)
            code = response.get('retcode')
            row['actions'].append({'post_id': pid, 'retcode': code})
            if code != 0:
                row['status'] = failure(code)
                stopped = True
                break
            time.sleep(2)
        if stopped:
            break

    after = report['after'] = points(up, auth)
    final_states = {s['mission_id']: s for s in after.get('states', [])}
    for row in pending:
        if row.get('status') in ('LOGIN', 'FAILED'):
            continue
        if after.get('retcode') == 0 and final_states.get(row['mission_id'], {}).get('is_get_award') is True:
            row['status'] = 'COMPLETED'
        else:
            row.update(status=failure(after.get('retcode')), reason='回读未确认奖励到账')
    statuses = {row['status'] for row in pending}
    report['status'] = 'LOGIN' if 'LOGIN' in statuses else 'FAILED' if 'FAILED' in statuses else 'COMPLETED'
    if after.get('retcode') == 0:
        report['earned_points'] = after.get('already_received_points', 0) - before.get('already_received_points', 0)
    return report
