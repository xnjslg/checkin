"""复用固定京东网页签名与签到函数，使用私有凭据并回查官方签到状态。"""

from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo
import jd_extra

ROOT = Path(__file__).resolve().parents[1]


def load_upstream(path, auth):
    spec = importlib.util.spec_from_file_location("jd_pinned_upstream", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cookies = auth["cookies"]
    # 当前官方微信网页登录下发 npin 而非旧 pin；请求本身不依赖 pin 字段。
    # 保留实际 Cookie，不重命名身份字段，最终由官方查询确认登录有效性。
    module.NEED_KEYS = ("thor", "flash")
    if not all(cookies.get(k) for k in (*module.NEED_KEYS, "__jda")):
        raise ValueError("登录凭据不完整")
    # 不调用上游 Windows 全局浏览器提取；只用本任务保存的京东会话。
    module.ensure_cookies = lambda verbose=False: (dict(cookies), False)
    module.UA = auth.get("user_agent") or module.UA
    module._SD_FILE = str(ROOT / "secrets/jd/sdtoken.json")
    module.today_str = lambda: datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    return module


def checked_state(module):
    status, raw = module.query()
    if module._is_login_err(raw):
        return {"ok": False, "login_expired": True, "http": status}
    if status != 200:
        return {"ok": False, "http": status}
    state = module.parse_sign_state(raw)
    # 报告不保留活动标识、原始响应或账号信息。
    return {key: state.get(key) for key in ("ok", "done", "continueSignDay", "status")}


def run(module, readonly=False):
    before = checked_state(module)
    report = {"before": before, "reward_receipt_beans": 0, "reward_balance_verified": False}
    if before.get("login_expired"):
        return "LOGIN", report
    if not before.get("ok"):
        return "FAILED", report
    if readonly:
        return "STATUS", report
    if before.get("done"):
        return "ALREADY", report
    time.sleep(4)
    result = module.run_auto()
    report["execution"] = {k: result.get(k) for k in ("ok", "state", "beans")}
    report["reward_receipt_beans"] = result.get("beans", 0)
    time.sleep(4)
    after = checked_state(module)
    report["after"] = after
    if result.get("state") == "login_expired" or after.get("login_expired"):
        return "LOGIN", report
    if after.get("ok") and after.get("done") and result.get("ok"):
        return ("ALREADY" if result.get("state") == "already" else "COMPLETED"), report
    return "FAILED", report


def main():
    os.umask(0o077)
    os.environ["TZ"] = "Asia/Shanghai"
    if hasattr(time, "tzset"):
        time.tzset()
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    output = ROOT / ".runtime/reports/jd" / now.strftime("%Y%m%d-%H%M%S-%f.json")
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    report = {"time": now.isoformat()}
    try:
        auth_path = Path(os.environ["JD_AUTH"])
        auth = json.loads(auth_path.read_text())
        module = load_upstream(Path(sys.argv[1]), auth)
        state, detail = run(module, readonly="--status" in sys.argv[2:])
        report.update(detail)
        selected = [x.strip() for x in os.environ.get("JD_EXTRA_TASKS", "").split(",") if x.strip()]
        if selected and state in ("ALREADY", "COMPLETED") and "--status" not in sys.argv[2:]:
            report["extras"] = jd_extra.run(module, auth, selected)
            if any(not item.get("ok") for item in report["extras"].values()):
                report["base_state"] = state
                state = "PARTIAL"
    except (FileNotFoundError, KeyError, ValueError):
        state = "LOGIN"
        report["error"] = "登录配置缺失或不完整"
    except Exception as exc:
        state = "FAILED"
        # 网络错误文本可能含签名 URL，不向终端或报告输出。
        report["error_type"] = type(exc).__name__
    report["state"] = state
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    output.chmod(0o600)
    if state == "PARTIAL":
        print("JD " + report["base_state"])
        print("JD FAILED")
    else:
        print("JD " + state)
    print("官方奖励回执京豆：%s；余额到账另行核验" % report.get("reward_receipt_beans", 0))
    print("报告：" + str(output))
    return 0 if state in ("STATUS", "ALREADY", "COMPLETED") else 1


if __name__ == "__main__":
    sys.exit(main())
