"""将阿里云盘脚本轮换的令牌写回本地 JSON 文件。"""

import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile


TOKEN_KEY = "ALIYUN_REFRESH_TOKEN"
STORE_KEY = "CHECKIN_ALIYUN_ENV_FILE"


def read_store(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError
        settings = json.load(stream)
    if not isinstance(settings, dict) or not isinstance(settings.get(TOKEN_KEY), str):
        raise ValueError
    return settings


def write_token(path, key, replacement, previous):
    if (
        key != TOKEN_KEY or not isinstance(previous, str) or not previous
        or not isinstance(replacement, str) or not replacement
        or replacement != replacement.strip() or any(char in replacement for char in "\r\n\x00")
    ):
        raise ValueError

    settings = read_store(path)
    # Preserve CRLF, blank lines and spacing in other account entries.
    parts = re.split(r"(\r?\n)", settings[TOKEN_KEY])
    matches = [index for index in range(0, len(parts), 2) if parts[index].strip() == previous]
    if len(matches) != 1:
        raise ValueError
    index = matches[0]
    before, _, after = parts[index].partition(previous)
    parts[index] = before + replacement + after
    settings[TOKEN_KEY] = "".join(parts)

    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(settings, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def run(script, store):
    fd = os.open(
        store.with_name(f".{store.name}.aliyun.lock"),
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = read_store(store)[TOKEN_KEY]
        accounts = [token.strip() for token in current.split("\n") if token.strip()]
        if not accounts or len(set(accounts)) != len(accounts) or current != os.environ.get(TOKEN_KEY):
            raise ValueError

        persistence_failed = False

        def update(key, replacement, previous=None):
            nonlocal persistence_failed
            try:
                write_token(store, key, replacement, previous)
            except (OSError, ValueError):
                persistence_failed = True
                return False
            return True

        spec = importlib.util.spec_from_file_location("_checkin_aliyun", script)
        if spec is None or spec.loader is None:
            raise ValueError
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.auto_update_token = True
        module.privacy_mode = True
        module.show_token_in_notification = False
        module.hadsend = False
        module.update_environment_variable = update
        module.main()

        if persistence_failed:
            print("❌ 阿里云盘令牌写回失败", file=sys.stderr)
            return 3
        return 0


def main():
    try:
        if len(sys.argv) != 2 or not os.environ.get(STORE_KEY):
            raise ValueError
        script = Path(sys.argv[1])
        store = Path(os.environ[STORE_KEY])
        if not script.is_absolute() or script.name != "aliyunpan_checkin.py" or not store.is_absolute():
            raise ValueError
        return run(script, store)
    except Exception:
        print("❌ 阿里云盘本地续期未能运行，请检查脚本和凭据文件", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
