"""Prepare pinned third-party script checkouts and install dependencies on request."""

import fcntl
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class SetupError(RuntimeError):
    """A source could not be prepared or its dependencies could not be installed."""


MARKER = ".checkin-revision"
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_SOURCE_BYTES = 256 * 1024 * 1024
MAX_ENTRIES = 20_000


def _download(repo: str, revision: str, destination: Path) -> None:
    url = f"https://codeload.github.com/{repo}/tar.gz/{revision}"
    request = Request(url, headers={"User-Agent": "checkin-source-setup"})
    try:
        with urlopen(request, timeout=30) as response, destination.open("xb") as output:
            size = 0
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_ARCHIVE_BYTES:
                    raise SetupError(f"{repo} 的下载包超过大小限制")
                output.write(chunk)
    except HTTPError as exc:
        raise SetupError(f"下载 {repo} 失败，GitHub 返回 HTTP {exc.code}") from exc
    except (URLError, TimeoutError) as exc:
        raise SetupError(f"下载 {repo} 失败，无法连接 GitHub codeload 或请求超时") from exc


def _extract(archive: Path, destination: Path, expected_root: str) -> None:
    destination.mkdir(mode=0o700)
    source_bytes = 0
    with tarfile.open(archive, mode="r:gz") as tar:
        for count, entry in enumerate(tar, start=1):
            source_bytes += entry.size
            if count > MAX_ENTRIES or source_bytes > MAX_SOURCE_BYTES:
                raise SetupError("源码包解压后超过大小或文件数限制")

            path = PurePosixPath(entry.name)
            if (
                path.is_absolute()
                or not path.parts
                or path.parts[0].casefold() != expected_root.casefold()
                or ".." in path.parts
                or "\\" in entry.name
            ):
                raise SetupError("源码包包含异常路径")
            if not (entry.isdir() or entry.isfile()):
                raise SetupError("源码包包含链接或特殊文件")

            relative = path.parts[1:]
            if not relative:
                if not entry.isdir():
                    raise SetupError("源码包缺少有效的根目录")
                continue

            target = destination.joinpath(*relative)
            if entry.isdir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
                continue

            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tar.extractfile(entry) as contents, target.open("xb") as output:
                shutil.copyfileobj(contents, output)
            target.chmod(0o700 if entry.mode & 0o100 else 0o600)


def prepare_source(source: dict, checkout: Path) -> None:
    """Download a pinned public GitHub commit into a new checkout directory."""
    repo = source["repo"]
    revision = source["revision"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repo):
        raise SetupError("来源须为 GitHub 的 Owner/Repo")
    if repo.split("/", 1)[1] in {".", ".."} or not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise SetupError("来源须指定完整的 40 位 Git 提交哈希")

    expected_marker = f"{repo}@{revision}\n"
    marker = checkout / MARKER
    try:
        checkout.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = checkout.parent / f".{checkout.name}.prepare.lock"
        with lock_path.open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            if checkout.exists() or checkout.is_symlink():
                if (
                    not checkout.is_symlink()
                    and not marker.is_symlink()
                    and marker.is_file()
                    and marker.read_text(encoding="utf-8") == expected_marker
                ):
                    return
                raise SetupError(f"来源目录已存在且版本无法确认，保留现有目录 {checkout}")

            with tempfile.TemporaryDirectory(prefix=".checkin-prepare-", dir=checkout.parent) as temp:
                staging = Path(temp)
                archive = staging / "source.tar.gz"
                tree = staging / "checkout"
                _download(repo, revision, archive)
                _extract(archive, tree, f"{repo.split('/', 1)[1]}-{revision}")
                with (tree / MARKER).open("x", encoding="utf-8") as output:
                    output.write(expected_marker)
                if checkout.exists() or checkout.is_symlink():
                    raise SetupError(f"准备期间出现同名目录，保留现有目录 {checkout}")
                tree.rename(checkout)
    except (OSError, UnicodeError, tarfile.TarError) as exc:
        raise SetupError(f"无法准备 {repo} 的源码，{exc}") from exc


def install_dependencies(source: dict, checkout: Path, python: Path) -> None:
    """Run the catalog's pip commands with the selected environment interpreter."""
    if not python.is_absolute() or not python.is_file():
        raise SetupError("安装依赖需要指定有效的 Python 虚拟环境解释器绝对路径")

    for arguments in source.get("install", []):
        if not isinstance(arguments, list) or not arguments or not all(
            isinstance(argument, str) for argument in arguments
        ):
            raise SetupError("来源的 install 字段须由 pip 参数列表组成")
        command = [str(python), "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
        try:
            subprocess.run(command + arguments, cwd=checkout, check=True)
        except OSError as exc:
            raise SetupError(f"无法运行 {source['repo']} 的依赖安装，{exc}") from exc
        except subprocess.CalledProcessError as exc:
            raise SetupError(f"{source['repo']} 的依赖安装失败，退出码 {exc.returncode}") from exc
