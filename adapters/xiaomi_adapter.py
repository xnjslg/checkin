"""复用固定 Litre 小米脚本，隔离业务凭据、限制免费任务并回查奖励。"""
from datetime import datetime
from decimal import Decimal
import fcntl
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
HASHES = {
    "xm_mijin.py": "9086c3fb8a5da67f8f9152a69f8de1c9f10d11b802541c6058234c7d7949a613",
    "_mishop_client.py": "f4c5733c9ebca37ccd8fe99c33e89d5dfb001dd387102b8063868ffd855a3897",
    "yp_rpsign.py": "27542a74a5a955788095aaf3f15f2b0536b3d530828776932e0d1fa4f36ceb6b",
}
READS = {
    ("shop-api.retail.mi.com", "/mtop/mf/usercenter/personalHome"),
    ("m.mi.com", "/mtop/navi/venue/page"),
    ("xiaomishop.retail.mi.com", "/mtop/xiaomishop/mi/amount/personal/center/info"),
    ("m.xiaomiyoupin.com", "/mtop/act/redPacketSign/getActInfo"),
    ("m.xiaomiyoupin.com", "/mtop/act/redPacketSign/getFetchRecord"),
    ("m.xiaomiyoupin.com", "/mtop/coupon/redpacket/get_user_balance"),
}
WRITES = {
    ("m.mi.com", "/mtop/mf/act/infinite/do"),
    ("m.mi.com", "/mtop/mf/act/infinite/done"),
    ("m.xiaomiyoupin.com", "/mtop/act/redPacketSign/clickSign"),
}


def save(file, data):
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = file.with_suffix(file.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    temp.chmod(0o600)
    temp.replace(file)


class Transport:
    def __init__(self, auth, readonly=False):
        self.auth, self.readonly = auth, readonly
        self.calls, self.raw = [], []

    def request(self, host, path, payload=None):
        url = urllib.parse.urlsplit(host + path)
        endpoint = (url.hostname, url.path)
        write = endpoint in WRITES
        if url.scheme != "https" or endpoint not in READS | WRITES or (write and self.readonly):
            raise ValueError("unapproved_request")
        # 上游个人中心查询硬编码了武汉坐标；当前只查询账户任务，不提交该位置。
        if url.path.endswith("/personalHome"):
            payload = [{}, {}]
        headers = {"Content-Type": "application/json", "Accept-Encoding": "gzip",
                   "Cookie": self.auth["cookie"], "User-Agent": self.auth["user_agent"],
                   "Origin": host, "Referer": self.auth.get("referer", host + "/")}
        # 仅使用当前账号捕获的业务头，不继承上游示例设备身份。
        headers.update({k: v for k, v in self.auth.get("headers", {}).items()
                        if k.lower() in {"x-user-agent", "xm-uuid", "mishop-client-id",
                                         "mishop-client-versioncode", "mishop-model", "locale"}})
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        req = urllib.request.Request(url.geturl(), data=body, headers=headers,
                                     method="GET" if payload is None else "POST")
        entry = {"host": url.hostname, "path": url.path, "write": write}
        self.calls.append(entry)
        # 不把包含业务票据的请求重定向至其他域名。
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        try:
            try:
                response = urllib.request.build_opener(NoRedirect()).open(req, timeout=25)
            except urllib.error.HTTPError as exc:
                response = exc
            with response:
                raw = response.read()
                status = response.code
            if raw.startswith(b"\x1f\x8b"):
                raw = gzip.decompress(raw)
            data = json.loads(raw)
            entry.update(http=status, code=data.get("code"))
            self.raw.append({"path": url.path, "response": data})
            if status != 200:
                raise RuntimeError("http_error")
            return status, json.dumps(data)
        except Exception:
            entry["state"] = "request_unconfirmed" if write else "query_failed"
            raise


def load(path, auth, io):
    def module(file, name):
        if hashlib.sha256(file.read_bytes()).hexdigest() != HASHES[file.name]:
            raise ValueError("upstream_changed")
        spec = importlib.util.spec_from_file_location(name, file)
        obj = importlib.util.module_from_spec(spec)
        sys.modules[name] = obj
        spec.loader.exec_module(obj)
        return obj
    if path.name == "xm_mijin.py":
        module(path.with_name("_mishop_client.py"), "_mishop_client")
        up = module(path, "xiaomi_mijin_upstream")
        up.transport_calls = io.calls
        up.post = lambda host, route, payload: io.request(host, route, [{}, payload])
        up.get = lambda host, route: io.request(host, route)
    else:
        up = module(path, "xiaomi_youpin_upstream")
        up.ACT_ID = auth["activity_id"]
        up.post = lambda route, payload, cookie=None: io.request(up.HOST, route, payload)
    return up


class Journal:
    def __init__(self, file, cookie):
        self.file = file
        self.account = hashlib.sha256(cookie.encode()).hexdigest()
        self.data = json.loads(file.read_text()) if file.exists() else {}

    def key(self, *parts):
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        return hashlib.sha256(json.dumps([self.account, today, *parts]).encode()).hexdigest()

    def set(self, key, state):
        self.data[key] = state
        save(self.file, self.data)


def run_youpin(up, journal, readonly=False):
    _, info = up.get_act_info()
    report = {"before_code": info.get("code")}
    if info.get("code") != 0:
        return ("LOGIN" if info.get("code") in (401, 40100, 40101) else "FAILED"), report
    data = info.get("data") or {}
    act, user = data.get("actInfo") or {}, data.get("signUserInfo") or {}
    _, balance = up.user_balance()
    before = (balance.get("data") or {}).get("totalAmount") if balance.get("code") == 0 else None
    report.update(signed_before=user.get("sign"), balance_before_fen=before, activity_status=act.get("status"))
    if readonly:
        return "STATUS", report
    if user.get("sign") is True:
        return "ALREADY", report
    if user.get("sign") is not False or act.get("status") != 1 or before is None:
        return "FAILED", {**report, "reason": "activity_or_account_state_unconfirmed"}
    key = journal.key("youpin", up.ACT_ID)
    if journal.data.get(key):
        return "FAILED", {**report, "reason": "previous_request_unconfirmed"}
    journal.set(key, "pending")
    _, result = up.click_sign()
    report.update(sign_code=result.get("code"), receipt_yuan=(result.get("data") or {}).get("amount"))
    _, after_info = up.get_act_info()
    _, after_balance = up.user_balance()
    after = (after_balance.get("data") or {}).get("totalAmount") if after_balance.get("code") == 0 else None
    signed = (after_info.get("data") or {}).get("signUserInfo", {}).get("sign")
    report.update(signed_after=signed, balance_after_fen=after,
                  balance_delta_fen=float(Decimal(str(after)) - Decimal(str(before))) if after is not None else None)
    if result.get("code") == 0 and after_info.get("code") == 0 and signed is True and after is not None:
        journal.set(key, "confirmed")
        return "COMPLETED", report
    return "FAILED", report


def free_task(task):
    name = task.get("taskName") or ""
    if any(x in name for x in ("购买", "支付", "下单", "开通", "邀请", "助力", "下载", "充值", "兑换")):
        return False
    spec = task.get("taskSpecConfig") or {}
    return (task.get("type") == 110 and "签到" in name
            or task.get("type") == 200 and spec.get("subType") in (1, 2, 5)
            and spec.get("outerDone") is not True and "duration" in spec)


def run_mijin(up, journal, readonly=False):
    before = up.mi_coin()
    report = {"balance_before": before, "tasks": []}
    if before is None:
        calls = getattr(up, "transport_calls", [])
        return ("LOGIN" if calls and calls[-1].get("code") in (401, 40100, 40101) else "FAILED"), report
    listing = up.task_list()
    if not isinstance(listing, tuple) or len(listing) != 2 or not listing[0] or not listing[1]:
        return "FAILED", {**report, "reason": "task_list_unavailable"}
    tasks, act = listing
    for task in tasks:
        item = {"name": task.get("taskName"), "type": task.get("type")}
        report["tasks"].append(item)
        if not free_task(task):
            item["state"] = "needs_review"
            continue
        if readonly:
            item["state"] = "available"
            continue
        key = journal.key("mijin", act, task.get("id"))
        previous = journal.data.get(key)
        if previous:
            if previous.startswith("rejected:"):
                item.update(state="expired" if previous == "rejected:200006" else "rejected_today",
                            code=int(previous.split(":")[1]))
            else:
                item["state"] = "already_confirmed_today" if previous == "confirmed" else "previous_request_unconfirmed"
            continue
        duration = int((task.get("taskSpecConfig") or {}).get("duration") or 0)
        if not 0 <= duration <= 120:
            item["state"] = "duration_needs_review"
            continue
        journal.set(key, "pending")
        try:
            token, code, _ = up.do_task(act, task["id"])
            if code == 200001:
                journal.set(key, "confirmed")
                item["state"] = "already"
                continue
            if not token:
                if isinstance(code, int) and code != 0:
                    journal.set(key, "rejected:" + str(code))
                item.update(state="expired" if code == 200006 else "start_failed", code=code)
                continue
            if duration:
                time.sleep(duration + 1)
            result = up.done_task(token, act, task["type"])
            awards = (result.get("data") or {}).get("awardList") or []
            gain = sum(Decimal(str(a.get("awardValue") or 0)) for a in awards)
            item.update(code=result.get("code"), reward=float(gain))
            if result.get("code") == 200001 or result.get("code") == 0 and gain > 0:
                journal.set(key, "confirmed")
                item["state"] = "already" if result.get("code") == 200001 else "claimed"
            else:
                if isinstance(result.get("code"), int) and result["code"] != 0:
                    journal.set(key, "rejected:" + str(result["code"]))
                item["state"] = "reward_unconfirmed"
        except Exception as exc:
            item.update(state="request_unconfirmed", error_type=type(exc).__name__)
    after = up.mi_coin()
    report.update(balance_after=after, balance_delta=float(Decimal(str(after)) - Decimal(str(before))) if after is not None else None)
    if readonly:
        return "STATUS", report
    ok = [x for x in report["tasks"] if x["state"] in ("claimed", "already", "already_confirmed_today")]
    failed = [x for x in report["tasks"] if x not in ok and x["state"] != "needs_review"]
    if after is None or not ok:
        return "FAILED", report
    return ("PARTIAL" if failed else "COMPLETED" if any(x["state"] == "claimed" for x in ok) else "ALREADY"), report


def main():
    os.umask(0o077)
    kind, source = sys.argv[1:3]
    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d-%H%M%S-%f")
    target = ROOT / ".runtime/reports/xiaomi" / (kind + "-" + stamp + ".json")
    report, io = {}, None
    try:
        auth = json.loads(Path(os.environ["XIAOMI_AUTH"]).read_text())
        if not auth.get("cookie") or not auth.get("user_agent"):
            raise KeyError("missing_credentials")
        readonly = "--status" in sys.argv[3:]
        io = Transport(auth, readonly)
        up = load(Path(source), auth, io)
        folder = ROOT / "secrets/xiaomi"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (folder / (kind + ".lock")).open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            journal = Journal(folder / (kind + "-state.json"), auth["cookie"])
            state, report = (run_mijin if kind == "mijin" else run_youpin)(up, journal, readonly)
    except (FileNotFoundError, KeyError):
        state, report = "LOGIN", {"reason": "credentials_missing"}
    except Exception as exc:
        state, report = "FAILED", {"error_type": type(exc).__name__}
    report.update(state=state, calls=io.calls if io else [])
    save(target, report)
    if io:
        save(target.with_name(target.stem + "-private.json"), io.raw)
    print("XIAOMI " + state)
    print("报告：" + str(target))
    return 0 if state in ("COMPLETED", "ALREADY", "STATUS") else 1


if __name__ == "__main__":
    sys.exit(main())
