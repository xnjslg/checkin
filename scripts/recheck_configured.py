"""按统一入口预检并串行复跑已启用平台；逐项保存脱敏状态，原始输出仅存私有目录。"""
from datetime import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checkin


def main():
    os.umask(0o077)
    stamp = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d')
    output = checkin.ROOT / '.runtime/reports' / ('recheck-' + stamp)
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    private = checkin.ROOT / '.runtime/logs' / ('recheck-' + stamp)
    private.mkdir(parents=True, exist_ok=True, mode=0o700)
    sources, catalog = checkin.load_catalog()
    config = checkin.load_config(checkin.ROOT / 'config.json', sources, catalog)
    tasks = {k: checkin.resolve_task(t, config['tasks'].get(k, {})) for k, t in catalog.items()}
    ids = checkin.selected_ids(sys.argv[1:], tasks) if len(sys.argv) > 1 else [k for k in tasks if config['tasks'].get(k, {}).get('enabled')]
    if len(sys.argv) > 1:
        output = output / ('selected-' + datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%H%M%S'))
        output.mkdir(parents=True, exist_ok=True, mode=0o700)
    # 常用平台先跑，额外已配置的游戏奖励保持独立结果。
    preferred = ['wps', 'tastin', 'miyoushe', 'tianyi', 'sf', 'erke', 'huaruntong-wx', 'smzdm', 'caiyun']
    ids = [k for k in preferred if k in ids] + [k for k in ids if k not in preferred]
    plans = [checkin.check_task(tasks[k], sources, config, checkin.ROOT)[0] for k in ids]
    (output / 'plan.json').write_text(json.dumps(plans, ensure_ascii=False, indent=2) + '\n')
    rows = []
    with checkin.run_lock():
        for key in ids:
            task = tasks[key]
            row, runtime = checkin.check_task(task, sources, config, checkin.ROOT)
            start = time.monotonic()
            if runtime:
                command, cwd, env = runtime
                env['TZ'] = 'Asia/Shanghai'
                with (private / (key + '.log')).open('w') as log:
                    process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                               stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                    try:
                        code = process.wait(timeout=config['tasks'].get(key, {}).get('timeout', 180))
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                        row.update(status='timeout', detail='运行超时，写请求不自动重试')
                    else:
                        log.flush()
                        raw = (private / (key + '.log')).read_text(errors='replace')
                        row.update(status=checkin.classify_result(task, raw, code), detail=f'退出码 {code}')
            row['elapsed_seconds'] = round(time.monotonic() - start, 1)
            rows.append(row)
            (output / 'results.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n')
            print(json.dumps({'task': key, 'status': row['status'], 'seconds': row['elapsed_seconds']}, ensure_ascii=False), flush=True)
    (output / 'done.json').write_text(json.dumps({'date': stamp, 'count': len(rows), 'finished': True}) + '\n')
    print('RECHECK_FINISHED', flush=True)


if __name__ == '__main__':
    main()
