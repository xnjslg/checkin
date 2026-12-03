"""接入固定东东农场上游：核对小程序会话，领免费水和已达标奖励，浇水并回查。"""

from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
READS = {"farm_home", "farm_task_list", "farm_rain_round_icon", "apTaskList"}
WRITES = {"water_pop_window", "farm_red_dot", "apDoLimitTimeTask", "apTaskDrawAward", "farm_water"}


def run(module, cfg):
    original = module.call
    calls = []

    def call(appid, fid, body, config, **kwargs):
        if fid not in READS | WRITES:
            raise RuntimeError("unconfigured_farm_action")
        if fid in WRITES:
            cfg["_pending_action"] = fid
            module.save_cfg(cfg)
        kwargs["retry"] = 0
        raw = original(appid, fid, body, config, **kwargs)
        code, message, data = module.biz(raw)
        calls.append({"function": fid, "code": code})
        if not isinstance(raw, dict) or raw.get("_fail") or raw.get("_http") or code is None:
            raise RuntimeError("farm_request_unconfirmed")
        if fid in WRITES:
            cfg.pop("_pending_action", None)
            module.save_cfg(cfg)
        if code in (-201, "-201") or "unLogin" in str(message):
            raise RuntimeError("farm_login_expired")
        if code in (405, 6002, 6005, "405", "6002", "6005"):
            raise RuntimeError("farm_rate_limited")
        return raw

    module.call = call
    report = {"calls": calls}
    try:
        code, _, before = module.get_home(cfg)
        if str(code) not in ("0", "200"):
            raise RuntimeError("farm_home_rejected")
        fields = ("bottleWater", "treeLevel", "currentProcess", "hasPlantSku", "completeTimes")
        report["before"] = {k: before.get(k) for k in fields}
        if cfg.get("_pending_action"):
            return "FAILED", {**report, "reason": "previous_action_needs_review"}
        if before.get("hasPlantSku") is False:
            return "FAILED", {**report, "reason": "needs_crop_selection"}
        free_code, _ = module.claim_free_water(cfg)
        report["free_water_code"] = free_code
        if str(free_code) not in ("0", "200"):
            raise RuntimeError("free_water_rejected")
        module.report_visit(cfg)
        report["tasks"] = module.run_tasks(cfg, verbose=False)
        report["watering"] = module.run_water_loop(cfg, max_rounds=min(int(cfg.get("max_water_rounds", 40)), 40))
        code, _, after = module.get_home(cfg)
        report["after"] = {k: after.get(k) for k in fields}
        if str(code) not in ("0", "200") or not report["watering"].get("ok"):
            raise RuntimeError("farm_verification_failed")
        if report["tasks"].get("manual") or any(str(x["code"]) not in ("0", "200", "2031") for x in calls):
            return "PARTIAL", report
        return "COMPLETED", report
    except RuntimeError as exc:
        known = {"unconfigured_farm_action", "farm_request_unconfirmed", "farm_login_expired",
                 "farm_rate_limited", "farm_home_rejected", "free_water_rejected", "farm_verification_failed"}
        report["reason"] = str(exc) if str(exc) in known else type(exc).__name__
        return ("LOGIN" if str(exc) == "farm_login_expired" else "FAILED"), report
    finally:
        module.call = original
        module.save_cfg(cfg)


def main():
    os.umask(0o077)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    out = ROOT / ".runtime/reports/jd-farm" / (now.strftime("%Y%m%d-%H%M%S") + ".json")
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path = Path(os.environ["JD_FARM_AUTH"])
        cfg = json.loads(path.read_text())
        if not cfg.get("cookie"):
            raise ValueError("missing_cookie")
        spec = importlib.util.spec_from_file_location("jd_farm_pinned", sys.argv[1])
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.CFG_PATH = str(path)
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            state, report = run(module, cfg)
    except (KeyError, FileNotFoundError, ValueError):
        state, report = "LOGIN", {"reason": "missing_farm_credentials"}
    except Exception as exc:
        state, report = "FAILED", {"reason": type(exc).__name__}
    report.update(state=state, time=now.isoformat())
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if state == "PARTIAL":
        print("JD_FARM COMPLETED\nJD_FARM FAILED")
    else:
        print("JD_FARM " + state)
    print("报告：" + str(out))
    return 0 if state == "COMPLETED" else 1


if __name__ == "__main__":
    sys.exit(main())
