"""离线验证米游币任务次数、已完成跳过和奖励回读。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import miyoushe_missions as missions


def state(done=(), progress=None):
    rows = [{'mission_id': mid, 'is_get_award': True} for mid in done]
    rows += [{'mission_id': mid, 'happened_times': n} for mid, n in (progress or {}).items()]
    return {'retcode': 0, 'already_received_points': 30, 'states': rows}


def definitions():
    return {'retcode': 0, 'data': {'missions': [
        {'id': mid, 'mission_key': key, 'threshold': cap, 'is_auto_send_award': True}
        for mid, key, _, cap in missions.TASKS]}}


class MissionsTest(unittest.TestCase):
    def setUp(self):
        self.up = SimpleNamespace(MI_UA='test', mi_app_headers=lambda auth, body: {})
        self.auth = {'web_cookie': 'private-test-cookie'}
        self.calls = []
        self.action_code = 0
        self.definition = definitions()
        self.posts = [{'post': {'post_id': str(i)}, 'self_operation': {'attitude': 0}} for i in range(1, 7)]
        self.sleep = patch.object(missions.time, 'sleep')
        self.sleep.start()
        self.addCleanup(self.sleep.stop)

    def request(self, up, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if url.endswith('/getMissions'):
            return self.definition
        if url.endswith('/getForumPostList'):
            return {'retcode': 0, 'data': {'list': self.posts}}
        return {'retcode': self.action_code}

    def run_case(self, before, after=None):
        points = Mock(side_effect=[before, after] if after is not None else [before])
        return missions.run(self.up, self.auth, self.request, points)

    def test_all_tasks_verify_rewards_and_send_no_external_messages(self):
        result = self.run_case(state(), state([59, 60, 61]))
        self.assertEqual(result['status'], 'COMPLETED')
        actions = self.calls[2:]
        self.assertEqual(len(actions), 9)
        self.assertEqual(sum(c[1].endswith('/getPostFull') for c in actions), 3)
        likes = [c for c in actions if c[0] == 'POST']
        self.assertEqual(len(likes), 5)
        self.assertTrue(all(c[1].endswith('/post/upvote') and c[2]['json']['is_cancel'] is False for c in likes))
        self.assertTrue(actions[-1][1].endswith('/getShareConf'))

    def test_completed_day_only_reads_definitions(self):
        result = self.run_case(state([59, 60, 61]))
        self.assertEqual(result['status'], 'ALREADY')
        self.assertEqual(len(self.calls), 1)

    def test_remaining_likes_exclude_duplicates_and_preexisting_likes(self):
        self.posts[0]['self_operation']['attitude'] = 1
        self.posts.insert(2, self.posts[1])
        result = self.run_case(state([59, 61], {60: 3}), state([59, 60, 61]))
        self.assertEqual(result['status'], 'COMPLETED')
        ids = [c[2]['json']['post_id'] for c in self.calls if c[0] == 'POST']
        self.assertEqual(ids, ['2', '3'])

    def test_request_success_without_award_is_failure(self):
        result = self.run_case(state([59, 60]), state([59, 60]))
        self.assertEqual(result['status'], 'FAILED')
        self.assertEqual(result['missions'][-1]['reason'], '回读未确认奖励到账')

    def test_captcha_stops_subsequent_actions(self):
        self.action_code = 1034
        result = self.run_case(state(), state())
        self.assertEqual(result['status'], 'FAILED')
        self.assertEqual(len(self.calls), 3)

    def test_expired_cookie_stops_before_actions(self):
        result = self.run_case({'retcode': -100})
        self.assertEqual(result['status'], 'LOGIN')
        self.assertEqual(self.calls, [])

    def test_unavailable_tasks_do_not_trigger_legacy_actions(self):
        self.definition['data']['missions'] = []
        result = self.run_case(state())
        self.assertEqual({r['status'] for r in result['missions']}, {'UNAVAILABLE'})
        self.assertEqual(len(self.calls), 1)

    def test_increased_threshold_requires_review(self):
        self.definition['data']['missions'][0]['threshold'] = 100
        result = self.run_case(state())
        self.assertEqual(result['status'], 'FAILED')
        self.assertEqual(len(self.calls), 1)


if __name__ == '__main__':
    unittest.main()
