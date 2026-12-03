#!/usr/bin/env python3
"""管理固定版本的签到脚本，按任务执行并汇总结果。"""

import argparse
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys

from scripts.checkin_setup import SetupError, install_dependencies, prepare_source


ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / ".runtime"
SITOI_PANEL_CONFIG = Path("/ql/scripts/config.json")
OS_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR")
LABELS = {
    "untested": "待实测",
    "known-blocked": "已知阻塞",
    "missing": "缺少配置",
    "needs-opt-in": "需开启额外动作",
    "ready": "可启动",
    "completed": "已完成",
    "already": "已签到",
    "login": "需重新登录",
    "failed": "失败",
    "partial": "部分完成",
    "unknown": "结果未确认",
    "timeout": "超时",
    "prepared": "已准备",
}


class ConfigError(ValueError):
    """配置或任务选择无效。"""


def read_object(path):
    try:
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path.name} 的 JSON 格式错误（第 {exc.lineno} 行）") from exc
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"无法读取 {path.name}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} 需要是 JSON 对象")
    return data


def load_catalog():
    sources, tasks = {}, {}
    for path in sorted((ROOT / "catalog").glob("*.json")):
        part = read_object(path)
        for source_id, source in part["sources"].items():
            if source_id in sources:
                raise ConfigError(f"重复的脚本来源 {source_id}")
            sources[source_id] = source
        for task in part["tasks"]:
            if task["id"] in tasks:
                raise ConfigError(f"重复的任务 {task['id']}")
            tasks[task["id"]] = task
    if not tasks:
        raise ConfigError("任务目录为空")
    return sources, tasks


def load_config(path, sources, tasks):
    config = read_object(path) if path.exists() else {}
    for key, catalog in (("sources", sources), ("tasks", tasks)):
        options = config.get(key, {})
        if not isinstance(options, dict):
            raise ConfigError(f"{key} 需要是 JSON 对象")
        for item, value in options.items():
            if item not in catalog:
                raise ConfigError(f"未知的 {key} 配置项 {item}")
            if not isinstance(value, dict):
                raise ConfigError(f"{item} 的设置需要是 JSON 对象")
        config[key] = options
    for task_id, options in config["tasks"].items():
        for flag in ("enabled", "allow_actions", "persist_refresh"):
            if flag in options and not isinstance(options[flag], bool):
                raise ConfigError(f"{task_id}.{flag} 需要是布尔值")
        if options.get("persist_refresh") and task_id != "aliyun":
            raise ConfigError("persist_refresh 仅适用于阿里云盘")
        timeout = options.get("timeout", 180)
        if type(timeout) is not int or timeout < 1:
            raise ConfigError(f"{task_id}.timeout 需要是正整数")
    return config


def local_path(value, base):
    if not isinstance(value, str) or not value:
        raise ConfigError("文件路径需要是非空字符串")
    # Preserve the interpreter path so a venv's symlink still selects that venv.
    return Path(os.path.abspath(base / Path(value).expanduser()))


def resolve_task(task, options):
    selected = options.get("source", task["source"])
    if selected == task["source"]:
        return task
    for alternate in task.get("alternatives", []):
        if alternate["source"] == selected:
            defaults = {"id": task["id"], "name": task["name"], "status": "untested"}
            return defaults | alternate
    raise ConfigError(f"{task['id']} 不支持所选脚本来源")


def task_row(task, enabled, status, detail=""):
    return {
        "id": task["id"],
        "name": task["name"],
        "source": task["source"],
        "enabled": enabled,
        "status": status,
        "detail": detail,
        "actions": task.get("actions", []),
        "note": task.get("note", ""),
    }


def task_environment(task, options, source_options, base):
    env = {key: os.environ[key] for key in OS_ENV if key in os.environ}
    names = task.get("env", []) + task.get("optional_env", [])
    values = {key: os.environ[key] for key in names if key in os.environ}
    env_file = options.get("env_file", source_options.get("env_file"))
    if env_file:
        values.update(read_object(local_path(env_file, base)))
    for key in names:
        if key in values:
            if not isinstance(values[key], str) or "\x00" in values[key]:
                raise ConfigError(f"{key} 需要是有效字符串")
            env[key] = values[key]
    env.update(task.get("env_defaults", {}))
    env["PYTHONUNBUFFERED"] = "1"
    return env


def runtime_command(task, sources, config, base):
    options = config["tasks"].get(task["id"], {})
    source_options = config["sources"].get(task["source"], {})
    source = sources[task["source"]]
    source_root = source_options.get("path", str(RUNTIME / "sources" / task["source"]))
    cwd = local_path(options.get("path", source_root), base)
    if not cwd.is_dir():
        raise ConfigError("脚本目录尚未准备")
    if task["source"] == "sitoi" and SITOI_PANEL_CONFIG.is_file():
        raise ConfigError("青龙已有全局 /ql/scripts/config.json，会优先覆盖本任务配置")
    marker = cwd / ".checkin-revision"
    if marker.is_file():
        expected = f"{source['repo']}@{source['revision']}"
        if marker.read_text(encoding="utf-8").strip() != expected:
            raise ConfigError("已准备的脚本版本与任务目录记录不一致")
    for name in task.get("files", []):
        if not (cwd / name).is_file():
            raise ConfigError(f"缺少 {name}")
    if task.get("config_key"):
        config_file = next(name for name in task["files"] if name.endswith(".json"))
        accounts = read_object(cwd / config_file)
        for part in task["config_key"].split("."):
            accounts = accounts.get(part) if isinstance(accounts, dict) else None
        if isinstance(accounts, dict) and task["source"] == "zaizai":
            accounts = accounts.get("accounts")
        if not accounts:
            raise ConfigError(f"{config_file} 未配置 {task['config_key']}")
    env = task_environment(task, options, source_options, base)
    for name in task.get("env", []):
        if not env.get(name, "").strip():
            raise ConfigError(f"缺少环境变量 {name}")
    first, *args = task["argv"]
    args = [arg.replace("{project_root}", str(ROOT)) for arg in args]
    if first == "{python}":
        command = local_path(source_options.get("python", sys.executable), base)
        if args and args[0].endswith(".py") and not (cwd / args[0]).is_file():
            raise ConfigError(f"缺少脚本 {args[0]}")
    elif first == "{executable}":
        if "executable" not in source_options:
            raise ConfigError("请配置脚本来源的 executable 路径")
        command = local_path(source_options["executable"], base)
    else:
        raise ConfigError("脚本入口格式错误")
    if not command.is_file() or not os.access(command, os.X_OK):
        raise ConfigError("运行程序不存在或不可执行")
    if options.get("persist_refresh"):
        env_file = options.get("env_file", source_options.get("env_file"))
        if not env_file:
            raise ConfigError("保存阿里云盘令牌需要配置 env_file")
        store = local_path(env_file, base)
        if read_object(store).get("ALIYUN_REFRESH_TOKEN") != env["ALIYUN_REFRESH_TOKEN"]:
            raise ConfigError("请在 env_file 中设置 ALIYUN_REFRESH_TOKEN 后启用令牌保存")
        env["CHECKIN_ALIYUN_ENV_FILE"] = str(store)
        args = [str(ROOT / "adapters/aliyun_adapter.py"), str(cwd / args[0]), *args[1:]]
    return [str(command), *args], cwd, env


def check_task(task, sources, config, base):
    options = config["tasks"].get(task["id"], {})
    enabled = options.get("enabled", False)
    if task.get("status") == "known-blocked":
        return task_row(task, enabled, "known-blocked", task.get("note", "")), None
    if task.get("actions") and not options.get("allow_actions"):
        return task_row(task, enabled, "needs-opt-in", "请确认对应任务的额外动作"), None
    try:
        runtime = runtime_command(task, sources, config, base)
    except (ConfigError, OSError) as exc:
        detail = str(exc) if isinstance(exc, ConfigError) else "无法检查脚本目录"
        return task_row(task, enabled, "missing", detail), None
    return task_row(task, enabled, "ready"), runtime


def classify_result(task, output, returncode):
    signals = task.get("result", {})
    observed = {
        status
        for status, patterns in signals.items()
        if any(re.search(pattern, output, re.MULTILINE) for pattern in patterns)
    }
    positive = bool(observed & {"completed", "already"})
    if positive and (returncode or observed & {"failed", "login"}):
        return "partial"
    if "login" in observed:
        return "login"
    if returncode or "failed" in observed:
        return "failed"
    if "completed" in observed:
        return "completed"
    if "already" in observed:
        return "already"
    if "already" in observed:
        return "already"
    return "completed" if task.get("trusted_exit") else "unknown"


def run_task(task, row, runtime, timeout, output_path=None):
    """执行单个平台；可选将输出直接写入私有日志，进程中断也保留已输出内容。"""
    command, cwd, env = runtime
    started = False
    try:
        with ExitStack() as resources:
            log = None
            if output_path is not None:
                output_path = Path(output_path)
                output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd = os.open(output_path, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o600)
                log = resources.enter_context(os.fdopen(fd, "w+", encoding="utf-8", errors="replace"))
                os.fchmod(log.fileno(), 0o600)
            process = resources.enter_context(subprocess.Popen(
                command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=log if log is not None else subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True,
            ))
            started = True
            try:
                output, _ = process.communicate(timeout=timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate()
                if isinstance(exc, KeyboardInterrupt):
                    raise
                return row | {"status": "timeout", "detail": f"超过 {timeout} 秒"}
            if log is not None:
                log.flush()
                log.seek(0)
                output = log.read()
            status = classify_result(task, output, process.returncode)
            detail = f"退出码 {process.returncode}"
            if "CHECKIN_ALIYUN_ENV_FILE" in env:
                if process.returncode == 3:
                    detail = "阿里云盘令牌写回失败"
                if process.returncode == 2:
                    detail = "无法启动阿里云盘本地续期，请检查脚本和凭据文件"
            return row | {"status": status, "detail": detail}
    except OSError:
        if started:
            return row | {"status": "unknown", "detail": "进程已启动但读取结果失败，需核对官方状态"}
        return row | {"status": "failed", "detail": "无法准备私有日志或启动脚本"}


@contextmanager
def run_lock():
    RUNTIME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (RUNTIME / "run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ConfigError("已有一轮签到在执行") from exc
        yield


def selected_ids(ids, catalog):
    for item in ids:
        if item not in catalog:
            raise ConfigError(f"未知的来源或任务 {item}")
    return list(dict.fromkeys(ids))


def render(rows, use_json):
    if use_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    for row in rows:
        label = LABELS[row["status"]]
        message = row.get("detail") or (row.get("note") if row["status"] == "known-blocked" else "")
        detail = f" · {message}" if message else ""
        actions = " · 额外动作 " + "、".join(row["actions"]) if row.get("actions") else ""
        schedule = " · 已启用" if row.get("enabled") else ""
        print(f"{row['id']:<19} {row['name']} [{row['source']}] {label}{schedule}{detail}{actions}")
    if not rows:
        print("没有选中的任务。使用 list 查看任务，或在配置中启用任务。")


def prepare_sources(args, sources, config, base):
    rows = []
    for source_id in selected_ids(args.ids or list(sources), sources):
        row = {"id": source_id, "name": "", "source": source_id, "status": "prepared"}
        source = sources[source_id]
        options = config["sources"].get(source_id, {})
        checkout = local_path(options.get("path", str(RUNTIME / "sources" / source_id)), base)
        try:
            prepare_source(source, checkout)
            if source["kind"] == "external":
                row["detail"] = "已下载源码，运行时仍需配置 executable"
            elif args.install:
                if "python" not in options:
                    raise SetupError("安装依赖前请明确配置该来源的 python 路径")
                install_dependencies(source, checkout, local_path(options["python"], base))
        except (SetupError, OSError) as exc:
            row.update(status="failed", detail=str(exc))
        rows.append(row)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config.json", help="用户配置文件")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="列出所有任务")
    for name, description in (
        ("plan", "预览选中的任务和配置状态"),
        ("run", "执行选中的任务"),
        ("prepare", "下载固定版本的脚本"),
    ):
        command = commands.add_parser(name, help=description)
        command.add_argument("ids", nargs="*", metavar="ID")
        if name == "prepare":
            command.add_argument("--install", action="store_true", help="为显式指定的 Python 安装依赖")
    args = parser.parse_args(argv)
    try:
        sources, catalog = load_catalog()
        base = args.config.resolve().parent
        if args.config != ROOT / "config.json" and not args.config.is_file():
            raise ConfigError(f"找不到用户配置 {args.config}")
        config = load_config(args.config, sources, catalog)
        if args.command == "prepare":
            rows = prepare_sources(args, sources, config, base)
            render(rows, args.json)
            return int(any(row["status"] == "failed" for row in rows))

        tasks = {
            key: resolve_task(task, config["tasks"].get(key, {}))
            for key, task in catalog.items()
        }
        enabled_ids = [key for key in tasks if config["tasks"].get(key, {}).get("enabled")]
        if args.command == "list":
            rows = [
                task_row(task, key in enabled_ids, task.get("status", "untested"))
                for key, task in tasks.items()
            ]
            render(rows, args.json)
            return 0

        ids = selected_ids(args.ids or enabled_ids, tasks)
        if args.command == "plan" or not ids:
            render([check_task(tasks[key], sources, config, base)[0] for key in ids], args.json)
            return 0

        rows = []
        with run_lock():
            for key in ids:
                task = tasks[key]
                row, runtime = check_task(task, sources, config, base)
                if runtime:
                    timeout = config["tasks"].get(key, {}).get("timeout", 180)
                    row = run_task(task, row, runtime, timeout)
                rows.append(row)
        render(rows, args.json)
        return int(any(row["status"] not in {"completed", "already"} for row in rows))
    except (ConfigError, OSError) as exc:
        print(f"checkin: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
