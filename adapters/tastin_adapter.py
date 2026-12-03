"""执行固定版本塔斯汀签到入口，按每个账号的服务端回执汇总结果。"""

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import re
import sys


ALREADY = re.compile(r"(?:您)?(?:今天|今日)(?:已经|已)(?:签到|签过到)(?:了)?(?:哦)?(?:[，,！!。].*)?")


def sign_status(response):
    if not isinstance(response, dict):
        return "FAILED", []
    message = str(response.get("msg") or "")
    if response.get("code") == 401:
        return "LOGIN", []
    if ALREADY.fullmatch(message) or message == "已签到":
        return "ALREADY", []
    result = response.get("result")
    rewards = result.get("rewardInfoList") if isinstance(result, dict) else None
    if response.get("code") == 200 and isinstance(rewards, list) and rewards:
        names = []
        for reward in rewards:
            if not isinstance(reward, dict):
                return "FAILED", []
            if reward.get("rewardName"):
                names.append(str(reward["rewardName"]))
            elif isinstance(reward.get("point"), (int, float)):
                names.append(f"{reward['point']} 积分")
            else:
                return "FAILED", []
        return "COMPLETED", names
    return "FAILED", []


def run(script):
    tokens = [line.strip() for line in os.environ.get("tsthbck", "").splitlines() if line.strip()]
    if not tokens:
        raise ValueError("缺少塔斯汀凭据")
    # 保持直连并在本地汇总，不加载上游的第三方代理和通知模块。
    sys.modules["freeproxy_helper"] = None
    sys.modules["notify"] = None
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        spec = importlib.util.spec_from_file_location("_checkin_tastin", script)
        if spec is None or spec.loader is None:
            raise ValueError("无法加载塔斯汀入口")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    original_request = module._tst_request
    statuses = []
    for index, token in enumerate(tokens, 1):
        state = {"status": "FAILED", "rewards": []}

        def request(credential, method, path, body=None):
            response = original_request(credential, method, path, body)
            if isinstance(response, dict) and response.get("code") == 401:
                state["status"] = "LOGIN"
            if path == "/api/sign/member/signV2":
                state["status"], state["rewards"] = sign_status(response)
                if state["status"] == "FAILED" and isinstance(response, dict):
                    message = str(response.get("msg") or "缺少明确奖励回执").replace(credential, "[REDACTED]")
                    message = re.sub(r"(?<!\d)(1\d{2})\d{4}(\d{4})(?!\d)", r"\1****\2", message)
                    state["rewards"] = [f"服务端返回 {response.get('code')}: {message}"]
            return response

        module._tst_request = request
        try:
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                module.yx(token)
        except Exception:
            if state["status"] not in {"LOGIN", "COMPLETED", "ALREADY"}:
                state["status"] = "FAILED"
        statuses.append(state["status"])
        detail = json.dumps(state["rewards"], ensure_ascii=False)
        print(f"TASTIN_ACCOUNT {index} {state['status']} {detail}")
    return int(any(status not in {"COMPLETED", "ALREADY"} for status in statuses))


def main():
    try:
        if len(sys.argv) != 2:
            raise ValueError("需要上游脚本路径")
        return run(Path(sys.argv[1]))
    except Exception:
        print("TASTIN_ACCOUNT 0 FAILED []")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
