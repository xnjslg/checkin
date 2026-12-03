"""检查项目目录归属，防止源码、临时文件和运行产物散落根目录。"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = {'AGENTS.md', 'README.md', 'MEMORY.md', 'checkin.py',
              'config.json', 'config.example.json', '.gitignore'}
ROOT_DIRS = {'adapters', 'catalog', 'deploy', 'docs', 'scripts', 'tests',
             'secrets', '.runtime', '__pycache__', '.git'}
SUFFIXES = {'adapters': {'.py', '.cjs'}, 'catalog': {'.json'},
            'docs': {'.md'}, 'scripts': {'.py', '.sh'}, 'tests': {'.py', '.cjs'},
            'deploy': {'.json', '.service', '.timer'}}


def violations(root=ROOT):
    errors = []
    for item in root.iterdir():
        if item.name not in (ROOT_DIRS if item.is_dir() else ROOT_FILES):
            errors.append(str(item.relative_to(root)) + '：未登记的根目录文件或目录')
    for name, suffixes in SUFFIXES.items():
        for item in (root / name).rglob('*'):
            relative = item.relative_to(root / name)
            if '__pycache__' in relative.parts:
                continue
            if any(p in {'secrets', '.runtime', 'node_modules'} for p in relative.parts):
                errors.append(str(item.relative_to(root)) + '：运行产物放入了源码目录')
            elif item.is_file() and item.suffix not in suffixes:
                errors.append(str(item.relative_to(root)) + '：文件类型与目录职责不符')
    return errors


def main():
    errors = violations()
    for error in errors:
        print(error, file=sys.stderr)
    if not errors:
        print('目录归属检查通过')
    return int(bool(errors))


if __name__ == '__main__':
    raise SystemExit(main())
