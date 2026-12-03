"""按持久清单串行执行已验证平台，记录每日检查点并防止未知写操作重放。"""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import checkin

ZONE = ZoneInfo('Asia/Shanghai')
DEFAULT_SCHEDULE = ROOT / 'deploy/schedule.json'
GOOD = {'completed', 'already', 'already_attempted', 'disabled'}
UNCERTAIN = {'pending', 'needs_review'}


def now():
    return datetime.now(ZONE)


def save(path, value):
    """原子写入私有文件；失败不留下半份检查点。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.write('\n')
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def paths():
    return ROOT / '.runtime/scheduler', ROOT / '.runtime/reports/scheduled'


def load_schedule(path):
    schedule = checkin.read_object(path)
    if (schedule.get('version') != 1 or schedule.get('timezone') != 'Asia/Shanghai'
            or not isinstance(schedule.get('daily_time'), str)
            or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', schedule['daily_time'])):
        raise checkin.ConfigError('定时配置版本、时区或时间与服务约定不符')
    entries = schedule.get('tasks')
    if not isinstance(entries, list) or not entries:
        raise checkin.ConfigError('定时任务清单不能为空')
    ids = [entry.get('id') for entry in entries if isinstance(entry, dict)]
    if (len(ids) != len(entries) or any(not isinstance(key, str) or
            not re.fullmatch(r'[a-z0-9-]+', key) for key in ids) or len(set(ids)) != len(ids)):
        raise checkin.ConfigError('定时任务 ID 无效或重复')
    return schedule, ids


def prepare(schedule_file):
    schedule, ids = load_schedule(schedule_file)
    sources, catalog = checkin.load_catalog()
    checkin.selected_ids(ids, catalog)
    config = checkin.load_config(ROOT / 'config.json', sources, catalog)
    prepared = []
    for key in ids:
        options = config['tasks'].get(key, {})
        task = checkin.resolve_task(catalog[key], options)
        if not options.get('enabled', False):
            row, runtime = checkin.task_row(task, False, 'disabled', '根配置已关闭，定时跳过'), None
        else:
            row, runtime = checkin.check_task(task, sources, config, ROOT)
        prepared.append((task, row, runtime, options.get('timeout', 180)))
    return schedule, prepared


def plan(schedule_file=DEFAULT_SCHEDULE):
    """仅预检：不取得执行锁、不创建运行文件、不提交业务请求。"""
    schedule, prepared = prepare(schedule_file)
    rows = [row for _, row, _, _ in prepared]
    result = {'mode': 'plan', 'timezone': schedule['timezone'],
              'daily_time': schedule['daily_time'], 'tasks': rows}
    return result, int(any(row['status'] not in {'ready', 'disabled'} for row in rows))


def load_checkpoint(state_dir):
    file = state_dir / 'checkpoint.json'
    state = checkin.read_object(file) if file.exists() else {'version': 1, 'days': {}}
    if state.get('version') != 1 or not isinstance(state.get('days'), dict):
        raise checkin.ConfigError('定时检查点无效，停止执行')
    for day, entries in state['days'].items():
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day) or not isinstance(entries, dict):
            raise checkin.ConfigError('定时检查点日期或任务结构无效')
        for key, item in entries.items():
            if (not isinstance(item, dict) or item.get('state') not in
                    {'pending', 'needs_review', 'finished'} or not isinstance(key, str)):
                raise checkin.ConfigError('定时检查点状态无效')
    return state


def blocked_attempt(state, task_id):
    for day, entries in state['days'].items():
        item = entries.get(task_id)
        if item and item['state'] in UNCERTAIN:
            return day, item
    return None


def report_path(report_dir, run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r'\d{8}T\d{6}-[a-f0-9]{8}', run_id):
        raise checkin.ConfigError('定时运行标识无效')
    return report_dir / run_id / 'summary.json'


def write_report(state_dir, report_dir, report):
    target = report_path(report_dir, report['run_id'])
    save(target, report)
    save(state_dir / 'latest.json', {'run_id': report['run_id'], 'status': report['status'],
                                    'report': str(target), 'ended_at': report.get('ended_at')})


def finish_interrupted(state_dir, report_dir, reason='process_interrupted'):
    """只在持有共享运行锁时收尾上次运行，保留需要人工核对的检查点。"""
    active_file = state_dir / 'active.json'
    if not active_file.exists():
        return None
    active = checkin.read_object(active_file)
    target = report_path(report_dir, active.get('run_id'))
    report = checkin.read_object(target)
    if report.get('ended_at'):
        active_file.unlink()
        return None
    checkpoint = load_checkpoint(state_dir)
    for entries in checkpoint['days'].values():
        for key, item in entries.items():
            if item.get('run_id') == report['run_id'] and item['state'] == 'pending':
                item.update(state='needs_review', status='unknown', ended_at=now().isoformat())
                if not any(row['id'] == key for row in report['tasks']):
                    report['tasks'].append({'id': key, 'status': 'running',
                                            'started_at': item.get('started_at')})
    save(state_dir / 'checkpoint.json', checkpoint)
    for row in report['tasks']:
        if row['status'] == 'running':
            row.update(status='needs_review', detail='进程中断，需核对官方结果后恢复',
                       ended_at=now().isoformat())
    report.update(status='interrupted', ended_at=now().isoformat(), reason=reason)
    write_report(state_dir, report_dir, report)
    active_file.unlink()
    return report


def finalize():
    """供 systemd ExecStopPost 调用，不执行任何平台操作。"""
    state_dir, report_dir = paths()
    if not (state_dir / 'active.json').exists():
        return None
    with checkin.run_lock():
        result = os.environ.get('SERVICE_RESULT', 'process_interrupted')
        allowed = {'success', 'resources', 'timeout', 'exit-code', 'signal', 'core-dump',
                   'watchdog', 'start-limit-hit', 'process_interrupted'}
        return finish_interrupted(state_dir, report_dir,
                                  result if result in allowed else 'process_interrupted')


def resolve(task_id, day, reason):
    """官方结果经人工核对后解除指定检查点；不补跑当天任务。"""
    if not re.fullmatch(r'[a-z0-9-]+', task_id) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        raise checkin.ConfigError('解除检查点必须指定有效任务和日期')
    if not reason or not reason.strip():
        raise checkin.ConfigError('解除检查点必须记录官方核验依据')
    with checkin.run_lock():
        state_dir, report_dir = paths()
        finish_interrupted(state_dir, report_dir)
        state = load_checkpoint(state_dir)
        item = state['days'].get(day, {}).get(task_id)
        if not item or item['state'] not in UNCERTAIN:
            raise checkin.ConfigError('指定检查点不存在或不需要解除')
        item.update(state='finished', reviewed_at=now().isoformat(), review_reason=reason.strip())
        save(state_dir / 'checkpoint.json', state)
        return {'task': task_id, 'day': day, 'state': 'finished', 'reviewed_at': item['reviewed_at'],
                'business_requests_sent': False}


def execute(schedule_file=DEFAULT_SCHEDULE):
    """串行执行清单；失败不重试，未知操作跨日期阻止重放。"""
    with checkin.run_lock():
        schedule, prepared = prepare(schedule_file)
        state_dir, report_dir = paths()
        finish_interrupted(state_dir, report_dir)
        checkpoint = load_checkpoint(state_dir)
        started = now()
        day = started.date().isoformat()
        run_id = started.strftime('%Y%m%dT%H%M%S') + '-' + uuid4().hex[:8]
        report = {'run_id': run_id, 'timezone': schedule['timezone'], 'day': day,
                  'started_at': started.isoformat(), 'ended_at': None, 'status': 'running',
                  'schedule': str(schedule_file), 'tasks': [],
                  'platform_reports': str(ROOT / '.runtime/reports')}
        target_dir = report_path(report_dir, run_id).parent
        save(target_dir / 'plan.json', {'tasks': [row for _, row, _, _ in prepared]})
        write_report(state_dir, report_dir, report)
        save(state_dir / 'active.json', {'run_id': run_id, 'pid': os.getpid()})
        todays = checkpoint['days'].setdefault(day, {})
        for task, planned, runtime, timeout in prepared:
            key = task['id']
            row = dict(planned)
            row.update(started_at=now().isoformat(), ended_at=None, elapsed_seconds=0)
            blocked = blocked_attempt(checkpoint, key)
            if row['status'] == 'disabled':
                pass
            elif blocked:
                row.update(status='needs_review', detail='存在结果未知的旧操作，禁止自动重放',
                           previous_day=blocked[0], previous_run_id=blocked[1].get('run_id'))
            elif key in todays:
                row.update(status='already_attempted', detail='今日已处理，不重复提交',
                           previous_status=todays[key].get('status'),
                           previous_run_id=todays[key].get('run_id'))
            elif runtime is None:
                todays[key] = {'state': 'finished', 'status': row['status'], 'run_id': run_id,
                               'started_at': row['started_at'], 'ended_at': now().isoformat()}
                save(state_dir / 'checkpoint.json', checkpoint)
            else:
                todays[key] = {'state': 'pending', 'status': 'running', 'run_id': run_id,
                               'started_at': row['started_at']}
                save(state_dir / 'checkpoint.json', checkpoint)
                row['status'] = 'running'
                raw_log = ROOT / '.runtime/logs/scheduled' / run_id / (key + '.log')
                row['raw_log'] = str(raw_log)
                report['tasks'].append(row)
                write_report(state_dir, report_dir, report)
                started_mono = time.monotonic()
                try:
                    command, cwd, env = runtime
                    runtime = command, cwd, {**env, 'TZ': 'Asia/Shanghai'}
                    result = checkin.run_task(task, dict(planned), runtime, timeout,
                                              output_path=raw_log)
                except Exception:
                    result = {'status': 'unknown', 'detail': '执行器异常，需核对官方结果'}
                row.update(result, elapsed_seconds=round(time.monotonic() - started_mono, 3))
                row['ended_at'] = now().isoformat()
                todays[key].update(state='needs_review' if row['status'] in {'timeout', 'unknown'}
                                   else 'finished', status=row['status'], ended_at=row['ended_at'])
                save(state_dir / 'checkpoint.json', checkpoint)
                save(target_dir / (key + '.json'), row)
                write_report(state_dir, report_dir, report)
                print(json.dumps({'task': key, 'status': row['status']}, ensure_ascii=False), flush=True)
                continue
            row['ended_at'] = now().isoformat()
            report['tasks'].append(row)
            save(target_dir / (key + '.json'), row)
            write_report(state_dir, report_dir, report)
        failed = any(row['status'] not in GOOD or (
            row['status'] == 'already_attempted' and
            row.get('previous_status') not in {'completed', 'already'}) for row in report['tasks'])
        report.update(status='attention_required' if failed else 'completed', ended_at=now().isoformat())
        write_report(state_dir, report_dir, report)
        (state_dir / 'active.json').unlink()
        return report, int(failed)


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--schedule', type=Path, default=DEFAULT_SCHEDULE)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--plan', action='store_true', help='仅预检，不提交任务或写检查点')
    modes.add_argument('--finalize', action='store_true', help='收尾被中断的运行，不重试任务')
    modes.add_argument('--resolve', metavar='TASK', help='官方结果核验后解除指定未知检查点，不补跑')
    parser.add_argument('--day', help='待解除检查点的北京时间日期 YYYY-MM-DD')
    parser.add_argument('--reason', help='人工核对的官方结果与证据位置，不含凭据')
    args = parser.parse_args(argv)
    try:
        if bool(args.resolve) != bool(args.day and args.reason) or (
                not args.resolve and (args.day or args.reason)):
            raise checkin.ConfigError('--resolve、--day、--reason 必须一起使用')
        if args.resolve:
            report, code = resolve(args.resolve, args.day, args.reason), 0
        elif args.finalize:
            report, code = finalize(), 0
        elif args.plan:
            report, code = plan(args.schedule)
        else:
            report, code = execute(args.schedule)
        if report is not None:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        return code
    except (checkin.ConfigError, OSError, ValueError, TypeError, KeyError):
        print('定时执行配置、运行锁或状态文件异常；本次不继续提交任务', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
