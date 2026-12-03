"""京东互动中心任务与抽奖、官方购物返豆；逐项回查，失败不重放写请求。"""

from datetime import datetime
import hashlib
import json
from pathlib import Path
import time
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
STATES = {"blocked_403", "query_failed", "task_rejected", "lottery_identifier_unverified", "draw_rejected",
          "shopping_api_rejected", "order_identifier_missing", "previous_claim_needs_review", "claim_rejected",
          "first_reward_parameters_missing", "claim_not_verified", "first_reward_not_verified",
          "tasks_not_verified", "draw_limit_reached"}


def safe_state(exc):
    return str(exc) if str(exc) in STATES else type(exc).__name__


class Journal:
    def __init__(self, path=None):
        self.path = path or ROOT / "secrets/jd/extra-state.json"
        self.day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False))
        tmp.chmod(0o600)
        tmp.replace(self.path)

    def blocked(self, part):
        return self.data.get("blocked", {}).get(part) == self.day

    def block(self, part):
        self.data.setdefault("blocked", {})[part] = self.day
        self.save()

    def attempt(self, key, daily=True):
        digest = hashlib.sha256((self.day + key if daily else key).encode()).hexdigest()
        if digest in self.data.setdefault("attempts", []):
            return False
        self.data["attempts"].append(digest)
        self.save()
        return True


def interact(module, journal):
    report = {"ok": False, "tasks": [], "draws": []}
    if journal.blocked("interact"):
        return {**report, "state": "blocked_403_today"}

    def query(fn, body):
        status, data = module.interact_api(fn, body)
        if status == 403:
            journal.block("interact")
            raise RuntimeError("blocked_403")
        if status != 200 or not data.get("success"):
            raise RuntimeError("query_failed")
        return data.get("data") or {}

    try:
        reward = query("pc_interact_reward_query", {"type": 0, "rk": False})
        tasks = query("pc_interact_assign_query", {"type": 1})
        report["chances_before"] = reward.get("usable")
        for task in tasks.get("assignmentInfoList") or []:
            if task.get("completionFlag") or task.get("extraType") not in module.AUTO_TASK_EXTRA_TYPES:
                continue
            if not task.get("id") or not journal.attempt("interact-task:" + str(task["id"])):
                continue
            result = module.interact_do_task(task)
            report["tasks"].append({"name": task.get("name"), "type": task.get("extraType"),
                                    "success": result.get("success"), "code": result.get("code"),
                                    "chance_gain": result.get("gain", 0)})
            if result.get("code") == "403":
                journal.block("interact")
            if not result.get("success"):
                raise RuntimeError("task_rejected")

        reward = query("pc_interact_reward_query", {"type": 0, "rk": False})
        usable = int(reward.get("usable") or 0)
        if usable:
            info = query("pc_interact_assign_query", {"type": 0})
            lottery = info.get("lotteryDrawInfo") or {}
            eaid = lottery.get("eaId") or lottery.get("id")
            if not eaid:
                raise RuntimeError("lottery_identifier_unverified")
            for index in range(min(usable, 30)):
                if not journal.attempt("interact-draw:%s:%s" % (eaid, index)):
                    continue
                result = module.interact_draw(eaid)
                report["draws"].append({"success": result.get("success"), "code": result.get("code"),
                                        "rewards": [{k: x.get(k) for k in ("kind", "name", "quantity", "quota", "threshold")}
                                                    for x in result.get("items", [])]})
                if result.get("code") == "403":
                    journal.block("interact")
                if not result.get("success"):
                    raise RuntimeError("draw_rejected")
        after = query("pc_interact_reward_query", {"type": 0, "rk": False})
        checked = query("pc_interact_assign_query", {"type": 1})
        report["chances_after"] = after.get("usable")
        report["tasks_after"] = [{"name": x.get("name"), "done": x.get("completionFlag")}
                                 for x in checked.get("assignmentInfoList", [])]
        if any(not x.get("completionFlag") and x.get("extraType") in module.AUTO_TASK_EXTRA_TYPES
               for x in checked.get("assignmentInfoList", [])):
            raise RuntimeError("tasks_not_verified")
        if usable > 30 and int(after.get("usable") or 0) > 0:
            raise RuntimeError("draw_limit_reached")
        report.update(ok=True, state="completed")
    except Exception as exc:
        # 只暴露本模块定义的状态；外部异常可能含签名或账号 URL。
        report["state"] = safe_state(exc)
    return report


class ShoppingClient:
    def __init__(self, auth):
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({"user-agent": auth["user_agent"], "referer": "https://h5.m.jd.com/",
                                     "cookie": "; ".join(k + "=" + v for k, v in auth["cookies"].items())})

    def call(self, function, body):
        if function not in ("manualCollectIndex", "manualCollectBeans", "firstCollectReward"):
            raise ValueError("unsupported shopping action")
        response = self.session.get("https://api.m.jd.com/client.action", params={
            "functionId": function, "appid": "ld", "client": "wh5", "clientVersion": "1.0.0",
            "body": json.dumps(body, separators=(",", ":"))}, timeout=25, allow_redirects=False)
        response.raise_for_status()
        data = response.json()
        if str(data.get("code")) != "0" or not isinstance(data.get("data"), dict):
            raise RuntimeError("shopping_api_rejected")
        return data["data"]


def shopping(client, journal):
    report = {"ok": False, "claimed_orders": 0}
    try:
        before = client.call("manualCollectIndex", {"rnClient": "1"})
        orders = before.get("orderList") or []
        report.update(balance_before=before.get("balanceBeans"), eligible_orders=len(orders))
        for order in orders:
            oid = order.get("orderIdStr")
            if not oid:
                raise RuntimeError("order_identifier_missing")
            if not journal.attempt("shopping:" + str(oid), daily=False):
                raise RuntimeError("previous_claim_needs_review")
            result = client.call("manualCollectBeans", {"orderIdList": [oid]})
            if result.get("collectStatus") != "0000":
                raise RuntimeError("claim_rejected")
            report["claimed_orders"] += 1
            time.sleep(2)
        first = before.get("firstCollectRewardQueryResult") or {}
        if first.get("canGetReward"):
            keys = ("encryptedProjectId", "encryptedAssignmentId", "biCouponValidationKey")
            if not all(first.get(k) for k in keys):
                raise RuntimeError("first_reward_parameters_missing")
            if not journal.attempt("shopping-first-reward", daily=False):
                raise RuntimeError("previous_claim_needs_review")
            result = client.call("firstCollectReward", {k: first[k] for k in keys})
            report["first_reward_coupon_count"] = len(result.get("couponList") or [])
        after = client.call("manualCollectIndex", {"rnClient": "1"}) if orders or first.get("canGetReward") else before
        report.update(balance_after=after.get("balanceBeans"), remaining_orders=len(after.get("orderList") or []))
        if orders and (report["remaining_orders"] or report["balance_after"] <= report["balance_before"]):
            raise RuntimeError("claim_not_verified")
        if first.get("canGetReward") and (after.get("firstCollectRewardQueryResult") or {}).get("canGetReward"):
            raise RuntimeError("first_reward_not_verified")
        report.update(ok=True, state="completed" if orders or first.get("canGetReward") else "no_eligible_orders")
    except Exception as exc:
        report["state"] = safe_state(exc)
    return report


def run(module, auth, selected):
    journal = Journal()
    results = {}
    for part in selected:
        if part == "interact":
            results[part] = interact(module, journal)
        elif part == "shopping":
            results[part] = shopping(ShoppingClient(auth), journal)
        else:
            results[part] = {"ok": False, "state": "unknown_extra"}
    return results
