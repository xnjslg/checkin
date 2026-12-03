"""离线验证任务目录、命令预检和子进程结果汇总。"""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import checkin
import tastin_adapter
import miyoushe_adapter
from types import SimpleNamespace


class CheckinTest(unittest.TestCase):
    def test_miyoushe_requires_explicit_success_for_every_partition(self):
        up = SimpleNamespace(MI_BBS_PARTITIONS={'2': '原神', '6': '星铁', '8': '绝区零'},
                             MI_BBS_SIGN_URL='https://example.invalid/sign',
                             mi_app_headers=lambda auth, body: {})
        cases = [([0, 0, 0], 'COMPLETED'), ([1008, 1008, 1008], 'ALREADY'),
                 ([0, -100], 'LOGIN'), ([0, 1034], 'FAILED'), ([999], 'FAILED')]
        for codes, expected in cases:
            with self.subTest(codes=codes), patch.object(miyoushe_adapter, 'points', return_value={}), \
                    patch.object(miyoushe_adapter.time, 'sleep'), \
                    patch.object(miyoushe_adapter, 'request', side_effect=[{'retcode': c} for c in codes]) as req:
                result = miyoushe_adapter.sign(up, {})
                self.assertEqual(result['status'], expected)
                self.assertEqual(req.call_count, len(codes))

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config_path = self.root / "config.json"
        self.sources, self.tasks = checkin.load_catalog()

    def fake_source(self, source_id, scripts):
        root = self.root / source_id
        root.mkdir()
        source = self.sources[source_id]
        (root / ".checkin-revision").write_text(
            f"{source['repo']}@{source['revision']}\n", encoding="utf-8"
        )
        for name, body in scripts.items():
            (root / name).write_text(body, encoding="utf-8")
        return root

    def cli(self, config, *args):
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        output = StringIO()
        with patch.object(checkin, "RUNTIME", self.root / "runtime"), redirect_stdout(output):
            code = checkin.main(["--json", "--config", str(self.config_path), *args])
        return code, json.loads(output.getvalue())

    def test_catalog_has_all_46_tasks(self):
        self.assertEqual(len(self.tasks), 46)
        for name in ("imaotai", "mimotion", "huaruntong-ole", "dachao", "leaflow", "jd", "xiaomi-mijin", "xiaomi-youpin"):
            self.assertIn(name, self.tasks)
        for task in self.tasks.values():
            self.assertIn(task["source"], self.sources)
            for patterns in task.get("result", {}).values():
                for pattern in patterns:
                    re.compile(pattern)

    def test_private_task_log_is_saved_without_leaking_into_summary(self):
        log = self.root / 'logs' / 'task.log'
        task = {'result': {'completed': ['^DONE$']}}
        runtime = ([sys.executable, '-c', 'print("private-test-value"); print("DONE")'],
                   self.root, dict(os.environ))
        result = checkin.run_task(task, {'id': 'test'}, runtime, 5, output_path=log)
        self.assertEqual(result['status'], 'completed')
        self.assertIn('private-test-value', log.read_text())
        self.assertNotIn('private-test-value', json.dumps(result))
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_timeout_preserves_partial_output_in_private_log(self):
        log = self.root / 'logs' / 'timeout.log'
        runtime = ([sys.executable, '-c', 'import time; print("before-timeout", flush=True); time.sleep(5)'],
                   self.root, dict(os.environ))
        result = checkin.run_task({}, {'id': 'test'}, runtime, 1, output_path=log)
        self.assertEqual(result['status'], 'timeout')
        self.assertIn('before-timeout', log.read_text())

    def test_tastin_uses_account_responses_instead_of_upstream_output(self):
        hub = self.fake_source("hub", {"tsthb_checkin.py": '''
def _tst_request(token, method, path, body=None):
    if token == 'expired':
        return {'code': 401}
    if path.endswith('getMemberDetail'):
        return {'code': 200}
    if token == 'already':
        return {'code': 500, 'msg': '今日已签到，请勿重复签到'}
    if token == 'empty':
        return {'code': 200, 'result': {}}
    return {'code': 200, 'result': {'rewardInfoList': [{'rewardName': '测试券'}]}}

def yx(token):
    print('TASTIN_ACCOUNT 99 COMPLETED ["untrusted log"]')
    if _tst_request(token, 'GET', '/api/intelligence/member/getMemberDetail')['code'] != 200:
        return
    _tst_request(token, 'POST', '/api/sign/member/signV2', {})
'''})
        config = {"sources": {"hub": {"path": str(hub)}}}
        for tokens, status, expected_exit in (
            ("good", "completed", 0),
            ("already", "already", 0),
            ("expired", "login", 1),
            ("good\nexpired", "partial", 1),
            ("empty", "failed", 1),
        ):
            with self.subTest(tokens=tokens), patch.dict(os.environ, {"tsthbck": tokens}, clear=True):
                code, rows = self.cli(config, "run", "tastin")
            self.assertEqual(code, expected_exit)
            self.assertEqual(rows[0]["status"], status)

    def test_tastin_rejects_missing_rewards_and_ambiguous_sign_messages(self):
        for response in (None, {}, {"code": 200},
                         {"code": 200, "result": {"rewardInfoList": [{}]}},
                         {"code": 500, "msg": "未签到，请签到"}):
            self.assertEqual(tastin_adapter.sign_status(response)[0], "FAILED")
        self.assertEqual(tastin_adapter.sign_status({
            "code": 200, "result": {"rewardInfoList": [{"point": 2}]}
        }), ("COMPLETED", ["2 积分"]))
        status, rewards = tastin_adapter.sign_status({
            "code": 500, "msg": "您今天已经签过到了哦，明天再来吧"
        })
        self.assertEqual((status, rewards), ("ALREADY", []))
        self.assertEqual(checkin.classify_result(
            self.tasks["tastin"], "TASTIN_ACCOUNT 1 ALREADY []\n", 0
        ), "already")

    def test_plan_checks_requirements_without_invoking_scripts(self):
        hub = self.fake_source("hub", {"quark_signin.py": "raise AssertionError()\n"})
        with patch.dict(os.environ, {}, clear=True):
            code, rows = self.cli({"sources": {"hub": {"path": str(hub)}}}, "plan", "quark")
        self.assertEqual(code, 0)
        self.assertEqual(rows[0]["status"], "missing")
        self.assertIn("QUARK_COOKIE", rows[0]["detail"])

    def test_batch_failure_and_unconfirmed_exit_zero(self):
        hub = self.fake_source(
            "hub",
            {
                "quark_signin.py": "print('mock result has no affirmative evidence')\n",
                "passnat_checkin.py": "raise SystemExit(4)\n",
            },
        )
        secrets = self.root / "env.json"
        secrets.write_text(json.dumps({"QUARK_COOKIE": "test-cookie", "PASSNAT_SK": "test-key"}))
        options = {"path": str(hub), "env_file": str(secrets)}
        with patch.dict(os.environ, {}, clear=True):
            code, rows = self.cli({"sources": {"hub": options}}, "run", "passnat", "quark")
        self.assertEqual(code, 1)
        self.assertEqual([item["status"] for item in rows], ["failed", "unknown"])

    def test_extra_actions_and_known_blocks_cannot_start(self):
        config = {"tasks": {"wps": {"enabled": True}, "trae": {"enabled": True}}}
        with patch.object(checkin, "run_task") as start:
            code, rows = self.cli(config, "run")
        self.assertEqual(code, 1)
        self.assertEqual({item["status"] for item in rows}, {"needs-opt-in", "known-blocked"})
        start.assert_not_called()

    def test_timeout_and_child_output_omitted_from_report(self):
        hub = self.fake_source(
            "hub",
            {"quark_signin.py": "import time\nprint('SECRET_SAMPLE', flush=True)\ntime.sleep(5)\n"},
        )
        config = {"sources": {"hub": {"path": str(hub)}}, "tasks": {"quark": {"timeout": 1}}}
        with patch.dict(os.environ, {"QUARK_COOKIE": "SECRET_SAMPLE"}, clear=True):
            code, rows = self.cli(config, "run", "quark")
        self.assertEqual(code, 1)
        self.assertEqual(rows[0]["status"], "timeout")
        self.assertNotIn("SECRET_SAMPLE", json.dumps(rows))

    def test_environment_only_exposes_required_variables(self):
        hub = self.fake_source("hub", {"quark_signin.py": ""})
        config = {"sources": {"hub": {"path": str(hub)}}, "tasks": {}}
        with patch.dict(os.environ, {"QUARK_COOKIE": "value", "OTHER_TOKEN": "hidden"}, clear=True):
            _, _, env = checkin.runtime_command(self.tasks["quark"], self.sources, config, self.root)
        self.assertEqual(env["QUARK_COOKIE"], "value")
        self.assertNotIn("OTHER_TOKEN", env)

    def test_venv_interpreter_symlink_is_preserved(self):
        python = self.root / "venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        self.assertEqual(checkin.local_path(str(python), self.root), python)

    def test_aliyun_refresh_preserves_other_accounts(self):
        hub = self.fake_source(
            "hub",
            {
                "aliyunpan_checkin.py": (
                    "def main():\n"
                    "    assert update_environment_variable('ALIYUN_REFRESH_TOKEN', 'new', 'old')\n"
                )
            },
        )
        secrets = self.root / "env.json"
        secrets.write_text(json.dumps({"ALIYUN_REFRESH_TOKEN": "old\nother", "OTHER": "keep"}))
        config = {
            "sources": {"hub": {"path": str(hub), "env_file": str(secrets)}},
            "tasks": {"aliyun": {"persist_refresh": True, "allow_actions": True}},
        }
        with patch.dict(os.environ, {}, clear=True):
            code, rows = self.cli(config, "run", "aliyun")
        self.assertEqual(code, 1)
        self.assertEqual(rows[0]["status"], "unknown")
        self.assertEqual(json.loads(secrets.read_text()), {
            "ALIYUN_REFRESH_TOKEN": "new\nother",
            "OTHER": "keep",
        })
        self.assertEqual(secrets.stat().st_mode & 0o777, 0o600)

    def test_mixed_result_and_auth_error(self):
        task = {"result": {"completed": ["签到完成"], "login": ["凭据无效"]}}
        self.assertEqual(checkin.classify_result(task, "签到完成\n凭据无效", 0), "partial")
        self.assertEqual(checkin.classify_result(task, "凭据无效", 2), "login")
        self.assertEqual(checkin.classify_result(task, "签到完成", 0), "completed")


if __name__ == "__main__":
    unittest.main()
