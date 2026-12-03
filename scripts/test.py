"""从任意工作目录运行目录检查、Python 离线测试和 Node 离线测试。"""
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'adapters'), str(ROOT / 'scripts')]
from scripts.check_layout import violations


def main():
    os.chdir(ROOT)
    errors = violations()
    if errors:
        print('\n'.join(errors), file=sys.stderr)
        return 1
    suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern='test_*.py')
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    node_tests = sorted((ROOT / 'tests').glob('test_*.cjs'))
    node_code = subprocess.run(['/usr/bin/node', '--test', *map(str, node_tests)], cwd=ROOT).returncode if node_tests else 0
    return int(not result.wasSuccessful() or node_code != 0)


if __name__ == '__main__':
    raise SystemExit(main())
