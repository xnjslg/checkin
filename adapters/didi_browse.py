"""通过官方 H5 完成三个免费浏览任务，按官方状态领奖并回查余额。"""
import argparse
import fcntl
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
TASKS = {
    "ut_look_through_car_rental_store_list": "浏览滴滴租车车型列表页",
    "ut_look_through_hotel_list": "浏览酒店列表看看住哪便宜",
    "ut_look_through_scan_flight": "浏览滴滴机票航班列表页",
}
HOME = "https://prod.didi.cn/welfare-center/index"


def save(file, value):
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = file.with_suffix(file.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temp.chmod(0o600)
    temp.replace(file)


def approved(task):
    """标题、类型及奖励同时匹配，避免活动替换成付费任务后继续执行。"""
    return (TASKS.get(task.get("type")) == task.get("title")
            and task.get("max_amount") == 2
            and any(x.get("type") == "ut_bonus" and x.get("value") == 2
                    for x in task.get("awards", []))
            and {x.get("type") for x in task.get("awards", [])}
            <= {"ut_bonus", "ut_center_progress"})


def decision(task, journal):
    if not approved(task):
        return "rules_changed"
    if task["status"] == "finish":
        return "already"
    # 结果未知时只读核对；即使仍显示 complete 也不自动重放领奖。
    if journal:
        return "previous_request_unconfirmed"
    return {"complete": "claim", "ing": "browse", "not_enroll": "enroll"}.get(
        task["status"], "unavailable")


class Runner:
    def __init__(self, page, auth, journal_file):
        self.page, self.auth, self.journal_file = page, auth, journal_file
        self.journal = json.loads(journal_file.read_text()) if journal_file.exists() else {}
        self.raw = []
        self.tasks, self.balance, self.exchange_value = [], None, None
        page.on("response", self.capture)

    def capture(self, response):
        u = urlparse(response.url)
        if u.hostname != "ut.xiaojukeji.com" or not u.path.startswith("/ut/welfare/api/"):
            return
        try:
            data = response.json()
        except Exception:
            return
        self.raw.append({"path": u.path, "response": data})
        if data.get("errno") == 0:
            payload = data.get("data") or {}
            if "/getTaskList/" in u.path:
                self.tasks = payload.get("task_list", [])
            if "getBubble" in u.path:
                self.balance = payload.get("bonus_info", {}).get("total_amount")
                self.exchange_value = payload.get("bonus_info", {}).get("exchange_total_amount")

    def home(self):
        self.tasks, self.balance = [], None
        from urllib.parse import urlencode
        city_id = str(self.auth.get("location", {}).get("cityId", ""))
        if not city_id.isdigit():
            raise RuntimeError("missing_city_id")
        self.page.goto(HOME + "?" + urlencode({"city_id": city_id}), wait_until="domcontentloaded", timeout=25000)
        for _ in range(30):
            self.page.wait_for_timeout(300)
            if self.tasks and self.balance is not None:
                return
        raise RuntimeError("welfare_state_unavailable")

    def find(self, kind):
        return next((x for x in self.tasks if x.get("type") == kind), None)

    def key(self, task):
        # 按北京时间区分每天的执行；账号使用摘要，不写入公开报告。
        return hashlib.sha256(json.dumps([
            datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
            self.auth["token"], task["activity_id"], task["task_id"]
        ]).encode()).hexdigest()

    def button(self, task):
        return self.page.locator(".task-list-item").filter(
            has_text=task["title"]).locator(".task-btn")

    def close_promos(self):
        # 官方营销弹窗关闭按钮；窄屏偶尔将按钮排到视口外，触发其已有点击处理器。
        for selector in (".all-close", ".yks-modal-close-btn"):
            for button in self.page.locator(selector).all():
                if button.is_visible():
                    button.dispatch_event("click")

    def browse(self, kind):
        route = self.auth.get("browse", {})
        required = {
            "ut_look_through_car_rental_store_list": ("city_name", "car_station"),
            "ut_look_through_hotel_list": ("hotel_city_name",),
            "ut_look_through_scan_flight": ("flight_origin",),
        }[kind]
        if any(not isinstance(route.get(k), str) or not route[k].strip() for k in required):
            raise RuntimeError("missing_browse_location")
        p = self.page
        p.wait_for_url("https://dtrip.xiaojukeji.com/**", timeout=15000)
        p.wait_for_timeout(2500)
        self.close_promos()
        if p.get_by_placeholder("请输入手机号").count() and p.get_by_placeholder("请输入手机号").first.is_visible():
            raise RuntimeError("business_login_required")
        if kind == "ut_look_through_car_rental_store_list":
            if "/ut-car-rental/" not in p.url:
                raise RuntimeError("unexpected_business_page")
            # 使用已配置的查询城市与取车地点，不提交租车订单。
            if route["city_name"] not in p.locator("body").inner_text()[:250]:
                city = p.locator(".take-car-container__pickup-container__place-cell__text")
                if not city.count():
                    raise RuntimeError("car_city_selector_changed")
                city.first.click()
                p.get_by_text(route["city_name"], exact=True).first.click()
                p.get_by_text(route["car_station"], exact=True).first.click()
            self.close_promos()
            for label in ("同意协议并选车", "立即选车"):
                button = p.get_by_text(label, exact=True)
                if button.count() and button.first.is_visible():
                    button.first.dispatch_event("click")
                    break
            p.get_by_text("搜车型", exact=True).first.wait_for(timeout=15000)
        elif kind == "ut_look_through_hotel_list":
            if "/hotel/pages/home/" not in p.url:
                raise RuntimeError("unexpected_business_page")
            if p.locator(".location-city-name").first.inner_text() != route["hotel_city_name"]:
                p.locator(".location-city-name").first.click()
                p.get_by_text(route["hotel_city_name"], exact=True).first.click()
                p.wait_for_timeout(600)
            self.close_promos()
            p.locator(".search-button").first.dispatch_event("click")
            p.wait_for_url("**/hotel/pages/list/**", timeout=15000)
        else:
            if "/poly-rebuild/pages/home/" not in p.url:
                raise RuntimeError("unexpected_business_page")
            # 使用配置的出发地查询航班，保留页面日期和目的地，不选择乘机人或预订。
            origin = p.locator(".from-text").first
            if origin.inner_text() != route["flight_origin"]:
                origin.click()
                drawer = p.locator(".drawer-container").filter(
                    has=p.get_by_text("选择出发地", exact=True)).first
                drawer.locator("input.search").fill(route["flight_origin"])
                drawer.get_by_text(route["flight_origin"], exact=True).first.click()
                drawer.wait_for(state="hidden")
            p.locator(".search-btn").first.click()
            p.wait_for_url("**/flights/pages/one-way/**", timeout=15000)
        p.wait_for_timeout(3000)
        return urlparse(p.url).path

    def task(self, kind, readonly):
        self.home()
        task = self.find(kind)
        result = {"title": TASKS[kind], "ok": False, "reward": 0}
        if not task:
            return {**result, "state": "task_absent"}
        key = self.key(task)
        action = decision(task, self.journal.get(key))
        result.update(before_status=task["status"], before_balance=self.balance)
        if action == "already":
            return {**result, "ok": True, "state": "already", "after_status": "finish"}
        if readonly:
            return {**result, "state": "status", "action_available": action}
        if action in ("enroll", "browse"):
            self.button(task).click()
            result["browsed_path"] = self.browse(kind)
            self.home()
            task = self.find(kind)
            if task and approved(task) and task["status"] == "finish":
                # 机票浏览可能由官方自动发奖，无需再点击领奖。
                return {**result, "ok": True, "state": "auto_claimed", "after_status": "finish",
                        "after_balance": self.balance,
                        "reward": float(self.balance) - float(result["before_balance"])}
            if not task or decision(task, self.journal.get(key)) != "claim":
                return {**result, "state": "browse_unconfirmed", "after_status": task and task["status"]}
            action = "claim"
        if action != "claim":
            return {**result, "state": action}
        self.journal[key] = "pending"
        save(self.journal_file, self.journal)
        offset = len(self.raw)
        self.button(task).click()
        self.page.wait_for_timeout(1500)
        receipts = [x["response"] for x in self.raw[offset:]
                    if x["path"] == "/ut/welfare/api/action/taskReward"]
        self.home()
        after = self.find(kind)
        result.update(after_status=after and after["status"], after_balance=self.balance,
                      reward_errno=receipts[-1].get("errno") if receipts else None)
        if after and after["status"] == "finish":
            self.journal[key] = "confirmed"
            result.update(ok=True, state="claimed", reward=float(self.balance) - float(result["before_balance"]))
        else:
            result["state"] = "reward_unconfirmed"
        save(self.journal_file, self.journal)
        return result


def run(auth, report_file, readonly=False):
    report = {"ok": False, "tasks": []}
    raw = []
    try:
        with sync_playwright() as pw:
            options = {"headless": True}
            if os.getenv("DIDI_CHROMIUM"):
                options["executable_path"] = os.environ["DIDI_CHROMIUM"]
            proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
            if proxy:
                options["proxy"] = {"server": proxy}
            browser = pw.chromium.launch(**options)
            try:
                # 与已验证 H5 一致使用鼠标事件；开启触屏却调用 click 会丢失 Mpx 的 tap。
                context = browser.new_context(viewport={"width": 390, "height": 844})
                if readonly:
                    # 页面会主动查询弹窗；只读模式禁止所有福利 action 接口。
                    context.route("https://ut.xiaojukeji.com/ut/welfare/api/action/**",
                                  lambda route: route.abort())
                storage = {k: v for k, v in auth.get("h5_storage", {}).items()
                           if k.startswith("didih5_trinity")}
                storage["didih5_trinity_login_ticket_role_30004"] = json.dumps(auth["token"])
                context.add_init_script("""(() => {
                  if (!['https://prod.didi.cn','https://dtrip.xiaojukeji.com'].includes(location.origin)) return;
                  for (const [k,v] of Object.entries(%s)) localStorage.setItem(k,v);
                })();""" % json.dumps(storage))
                page = context.new_page()
                page.set_default_timeout(8000)
                runner = Runner(page, auth, ROOT / "secrets/didi/browse-state.json")
                raw = runner.raw
                runner.home()
                report["before_balance"] = runner.balance
                for kind in TASKS:
                    try:
                        report["tasks"].append(runner.task(kind, readonly))
                    except Exception as exc:
                        # 不输出带 token 的 Playwright 导航错误或完整 URL。
                        report["tasks"].append({"title": TASKS[kind], "ok": False,
                                                "state": str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__})
                runner.home()
                report["after_balance"] = runner.balance
                report["after_exchange_value"] = runner.exchange_value
                report["balance_delta"] = float(runner.balance) - float(report["before_balance"])
                report["ok"] = all(x["ok"] for x in report["tasks"])
            finally:
                browser.close()
    except Exception as exc:
        report["error_type"] = type(exc).__name__
    save(report_file, report)
    save(report_file.with_name(report_file.stem + "-private.json"), raw)
    return report


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    # 同一账号并发运行不得重复点击领取。
    with (ROOT / "secrets/didi/browse.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = run(json.loads(Path(os.environ["DIDI_AUTH"]).read_text()), args.report, args.status)
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if result["ok"] or args.status else 1)
