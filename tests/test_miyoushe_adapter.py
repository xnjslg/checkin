"""验证社区签到风控与独立日常任务的执行边界。"""
from unittest import TestCase
from unittest.mock import patch

import miyoushe_adapter as mi


class MiyousheAdapterTests(TestCase):
    def report(self, code=1034, status='FAILED', state_code=0):
        return {'status': status, 'partitions': [{'retcode': code}],
                'after': {'retcode': state_code, 'total_points': 180}}

    def test_captcha_does_not_skip_independent_authorized_missions(self):
        with patch.object(mi.miyoushe_missions, 'run', return_value={
                'status': 'COMPLETED', 'after': {'retcode': 0, 'total_points': 240}}) as run:
            report, statuses = mi.finish_report(object(), {}, self.report())
        run.assert_called_once()
        self.assertEqual(statuses, ['FAILED', 'COMPLETED'])
        self.assertEqual(report['status'], 'PARTIAL')
        self.assertEqual(report['after']['total_points'], 240)

    def test_login_unknown_and_invalid_state_do_not_start_missions(self):
        for case in (self.report(-100, 'LOGIN'), self.report(-1),
                     self.report(state_code=-100), self.report(500)):
            with self.subTest(case=case), patch.object(mi.miyoushe_missions, 'run') as run:
                mi.finish_report(object(), {}, case)
                run.assert_not_called()

    def test_missions_captcha_remains_failure_without_sign_retry(self):
        with patch.object(mi.miyoushe_missions, 'run', return_value={
                'status': 'FAILED', 'after': {'retcode': 0, 'total_points': 180}}), \
                patch.object(mi, 'sign') as sign:
            report, _ = mi.finish_report(object(), {}, self.report())
        self.assertEqual(report['status'], 'FAILED')
        sign.assert_not_called()
