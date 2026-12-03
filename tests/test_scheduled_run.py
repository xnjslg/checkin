"""离线验证定时清单、每日去重、进程中断和未知副作用保护。"""
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import scheduled_run as scheduled


class ScheduledRunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.schedule = self.root / 'schedule.json'
        self.schedule.write_text(json.dumps({'version': 1, 'timezone': 'Asia/Shanghai',
                                             'daily_time': '09:30', 'tasks': [
                                                 {'id': 'wps'}, {'id': 'sf'}]}))
        self.config = {'sources': {}, 'tasks': {
            'wps': {'enabled': True}, 'sf': {'enabled': True},
            'baidu-netdisk': {'enabled': True}}}
        self.catalog = {key: {'id': key, 'name': key, 'source': 'local'}
                        for key in self.config['tasks']}
        self.clock = datetime(2024, 12, 3, 9, 30, tzinfo=scheduled.ZONE)
        self.patch(scheduled, 'ROOT', new=self.root)
        self.patch(scheduled.checkin, 'RUNTIME', new=self.root / '.runtime')
        self.patch(scheduled, 'now', side_effect=lambda: self.clock)
        self.patch(scheduled.checkin, 'load_catalog', return_value=({}, self.catalog))
        self.patch(scheduled.checkin, 'load_config', side_effect=lambda *a: self.config)
        self.patch(scheduled.checkin, 'check_task', side_effect=self.ready)
        self.run_task = self.patch(scheduled.checkin, 'run_task', side_effect=self.success)
        self.output = StringIO()
        redirect = redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def patch(self, obj, name, **kwargs):
        manager = patch.object(obj, name, **kwargs)
        result = manager.start()
        self.addCleanup(manager.stop)
        return result

    @staticmethod
    def ready(task, sources, config, root):
        return (scheduled.checkin.task_row(task, True, 'ready'),
                (['unused-command'], root, {}))

    @staticmethod
    def success(task, row, runtime, timeout, output_path=None):
        return {**row, 'status': 'completed', 'detail': '退出码 0'}

    def checkpoint(self):
        return json.loads((self.root / '.runtime/scheduler/checkpoint.json').read_text())

    def test_example_manifest_contains_registered_unique_tasks(self):
        manifest = Path(__file__).resolve().parents[1] / 'deploy/schedule.json'
        _, ids = scheduled.load_schedule(manifest)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids, ['miyoushe'])

    def test_plan_has_no_files_or_business_calls(self):
        report, code = scheduled.plan(self.schedule)
        self.assertEqual(code, 0)
        self.assertEqual([r['id'] for r in report['tasks']], ['wps', 'sf'])
        self.assertFalse((self.root / '.runtime').exists())
        self.run_task.assert_not_called()

    def test_manifest_and_enabled_both_required(self):
        self.config['tasks']['sf']['enabled'] = False
        report, code = scheduled.execute(self.schedule)
        self.assertEqual(code, 0)
        self.assertEqual([call.args[0]['id'] for call in self.run_task.call_args_list], ['wps'])
        self.assertEqual(report['tasks'][1]['status'], 'disabled')
        self.assertNotIn('baidu-netdisk', self.checkpoint()['days']['2024-12-03'])

    def test_second_daily_trigger_does_not_repeat(self):
        scheduled.execute(self.schedule)
        report, code = scheduled.execute(self.schedule)
        self.assertEqual(code, 0)
        self.assertEqual(self.run_task.call_count, 2)
        self.assertEqual({r['status'] for r in report['tasks']}, {'already_attempted'})
        self.clock += timedelta(days=1)
        scheduled.execute(self.schedule)
        self.assertEqual(self.run_task.call_count, 4)

    def test_explicit_failure_does_not_stop_next_task_or_retry_today(self):
        def outcomes(task, row, runtime, timeout, output_path=None):
            return {**row, 'status': 'failed' if task['id'] == 'wps' else 'completed'}
        self.run_task.side_effect = outcomes
        report, code = scheduled.execute(self.schedule)
        self.assertEqual(code, 1)
        self.assertEqual([r['status'] for r in report['tasks']], ['failed', 'completed'])
        repeated, repeated_code = scheduled.execute(self.schedule)
        self.assertEqual(self.run_task.call_count, 2)
        self.assertEqual(repeated_code, 1)
        self.assertEqual(repeated['status'], 'attention_required')
        self.assertEqual(repeated['tasks'][0]['previous_status'], 'failed')

    def test_unknown_and_timeout_remain_blocked_next_day(self):
        self.run_task.side_effect = lambda task, row, *a, **kwargs: {
            **row, 'status': 'unknown' if task['id'] == 'wps' else 'timeout'}
        scheduled.execute(self.schedule)
        self.clock += timedelta(days=1)
        report, code = scheduled.execute(self.schedule)
        self.assertEqual(code, 1)
        self.assertEqual(self.run_task.call_count, 2)
        self.assertEqual({r['status'] for r in report['tasks']}, {'needs_review'})

    def test_lock_conflict_does_not_create_checkpoint(self):
        @contextmanager
        def conflict():
            raise scheduled.checkin.ConfigError('已有一轮签到在执行')
            yield
        with patch.object(scheduled.checkin, 'run_lock', conflict):
            with self.assertRaises(scheduled.checkin.ConfigError):
                scheduled.execute(self.schedule)
        self.assertFalse((self.root / '.runtime/scheduler').exists())
        self.run_task.assert_not_called()

    def test_finalizer_marks_interrupted_and_next_day_keeps_pending_blocked(self):
        self.run_task.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            scheduled.execute(self.schedule)
        state = self.checkpoint()['days']['2024-12-03']['wps']
        self.assertEqual(state['state'], 'pending')
        report = scheduled.finalize()
        self.assertEqual(report['status'], 'interrupted')
        self.assertEqual(report['tasks'][0]['status'], 'needs_review')
        self.assertIsNotNone(report['ended_at'])
        self.assertFalse((self.root / '.runtime/scheduler/active.json').exists())
        self.clock += timedelta(days=1)
        self.run_task.side_effect = self.success
        report, code = scheduled.execute(self.schedule)
        self.assertEqual(code, 1)
        self.assertEqual([r['status'] for r in report['tasks']], ['needs_review', 'completed'])

    def test_next_start_recovers_interrupted_without_finalizer(self):
        self.run_task.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            scheduled.execute(self.schedule)
        self.run_task.side_effect = self.success
        report, code = scheduled.execute(self.schedule)
        self.assertEqual(code, 1)
        self.assertEqual([r['status'] for r in report['tasks']], ['needs_review', 'completed'])

    def test_reports_are_private_and_contain_times_and_task_results(self):
        report, code = scheduled.execute(self.schedule)
        state_dir, report_dir = scheduled.paths()
        latest = json.loads((state_dir / 'latest.json').read_text())
        target = Path(latest['report'])
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertIsNotNone(report['ended_at'])
        self.assertTrue((target.parent / 'wps.json').is_file())
        self.assertTrue((target.parent / 'plan.json').is_file())
        self.assertEqual(self.run_task.call_args.args[2][2]['TZ'], 'Asia/Shanghai')
        for row, call in zip(report['tasks'], self.run_task.call_args_list):
            expected_log = self.root / '.runtime/logs/scheduled' / report['run_id'] / (row['id'] + '.log')
            self.assertEqual(row['raw_log'], str(expected_log))
            self.assertEqual(call.kwargs['output_path'], expected_log)

    def test_corrupt_checkpoint_stops_before_business(self):
        state_dir, _ = scheduled.paths()
        scheduled.save(state_dir / 'checkpoint.json', {'version': 1, 'days': []})
        with self.assertRaises(scheduled.checkin.ConfigError):
            scheduled.execute(self.schedule)
        self.run_task.assert_not_called()

    def test_resolution_records_evidence_without_repeating_today(self):
        self.run_task.side_effect = lambda task, row, *a, **kwargs: {**row, 'status': 'unknown'}
        scheduled.execute(self.schedule)
        result = scheduled.resolve('wps', '2024-12-03', '官方状态已确认，证据保存在测试报告')
        self.assertFalse(result['business_requests_sent'])
        self.assertIn('review_reason', self.checkpoint()['days']['2024-12-03']['wps'])
        report, code = scheduled.execute(self.schedule)
        self.assertEqual([r['status'] for r in report['tasks']], ['already_attempted', 'needs_review'])
        self.assertEqual(self.run_task.call_count, 2)

    def test_resolve_requires_specific_unknown_checkpoint(self):
        with self.assertRaises(scheduled.checkin.ConfigError):
            scheduled.resolve('wps', '2024-12-03', '')
        with self.assertRaises(scheduled.checkin.ConfigError):
            scheduled.resolve('wps', '2024-12-03', '没有未知检查点')
        self.run_task.assert_not_called()

    def test_schedule_time_can_change_without_source_edit(self):
        config = json.loads(self.schedule.read_text())
        config['daily_time'] = '08:15'
        self.schedule.write_text(json.dumps(config))
        result, code = scheduled.plan(self.schedule)
        self.assertEqual(code, 0)
        self.assertEqual(result['daily_time'], '08:15')
        config['daily_time'] = '25:30'
        self.schedule.write_text(json.dumps(config))
        with self.assertRaises(scheduled.checkin.ConfigError):
            scheduled.plan(self.schedule)


if __name__ == '__main__':
    unittest.main()
