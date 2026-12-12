"""双实例端到端：源厂导出规则包，断网分厂试跑、拔盘续办、补领原件、找回回执。

源厂与分厂是两个互不连通的实例（独立进程、独立数据库），规则包只能经介质文件流转。
覆盖：导出文件可直接运行；缺 R4 阈值直接指出缺项；同名文件更换后的续办冲突；
原件可核实按下限 7 续跑，无从核实则等待原件并指出缺的签发件；回执仅凭原申请找回；
正式登记中的同名 R4 继续按下限 4 判断，正式报告只多一笔正式结果。
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request

BACKEND = Path(__file__).resolve().parent.parent
PYTHON = BACKEND / ".venv/bin/python"
SOURCE_PORT = 18231
BRANCH_PORT = 18232
SOURCE = f"http://127.0.0.1:{SOURCE_PORT}"
BRANCH = f"http://127.0.0.1:{BRANCH_PORT}"


def http(method, base, path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        base + path,
        data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        payload = error.read().decode("utf-8")
        try:
            return error.code, json.loads(payload)
        except json.JSONDecodeError:
            return error.code, {"detail": payload}


def wait_ready(base, proc, label):
    for _ in range(100):
        if proc.poll() is not None:
            raise RuntimeError(f"{label} 实例启动失败，退出码 {proc.returncode}")
        try:
            status, body = http("GET", base, "/api/health")
            if status == 200 and body.get("ok"):
                return
        except urllib.error.URLError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"{label} 实例健康检查超时")


class TwoInstanceTests(unittest.TestCase):
    """源厂下载 S7 → 分厂试跑 → 拔盘续办 → 补领原件 → 找回回执 → 正式入口隔离。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="offline_e2e_"))
        cls.procs = []
        cls.logs = []
        for name, port in (("source", SOURCE_PORT), ("branch", BRANCH_PORT)):
            home = cls.tmp / name
            home.mkdir()
            env = dict(
                os.environ,
                WORKBENCH_DB=str(home / "workbench.sqlite3"),
                DISPATCH_DB=str(home / "dispatch.sqlite3"),
            )
            log = (home / "server.log").open("w")
            cls.logs.append(log)
            proc = subprocess.Popen(
                [str(PYTHON), "-m", "uvicorn", "app.main:app",
                 "--host", "127.0.0.1", "--port", str(port)],
                cwd=BACKEND, env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            cls.procs.append(proc)
            wait_ready(f"http://127.0.0.1:{port}", proc, name)
        cls.medium = cls.tmp / "medium"
        cls.medium.mkdir()

    @classmethod
    def tearDownClass(cls):
        for proc in cls.procs:
            proc.terminate()
        for proc in cls.procs:
            proc.wait(timeout=10)
        for log in cls.logs:
            log.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_offline_package_trial_and_continuation(self):
        # ---- 源厂：登记 R1..R5 与规则集，R4 对测量值按下限 7 检查 ----
        thresholds = {"R1": "1", "R2": "2", "R3": "3", "R4": "7", "R5": "5"}
        for name, limit in thresholds.items():
            status, body = http("POST", SOURCE, "/api/intake/rule", {
                "规则名称": name, "校验类型": "范围", "阈值参数": limit, "适用字段": "测量值",
            })
            self.assertEqual(status, 201, body)
        status, body = http("POST", SOURCE, "/api/intake/ruleset", {
            "规则集名称": "设备验收规则集", "包含规则": "R1,R2,R3,R4,R5",
            "执行顺序": "sequential", "阻断策略": "fail-fast",
        })
        self.assertEqual(status, 201, body)
        ruleset_id = body["entry"]["id"]

        # ---- 源厂：导出离线规则包（签发编号、规则顺序、字段、实际阈值、校验类型）----
        status, package = http("GET", SOURCE, f"/api/offline/rule-package?ruleset_id={ruleset_id}")
        self.assertEqual(status, 200)
        self.assertTrue(package["签发编号"].startswith(f"ISSUE-{ruleset_id}-"))
        self.assertEqual(package["执行顺序"], "sequential")
        self.assertEqual([r["顺序"] for r in package["规则清单"]], [1, 2, 3, 4, 5])
        r4 = package["规则清单"][3]
        self.assertEqual((r4["规则名称"], r4["校验类型"], r4["适用字段"], r4["阈值参数"]),
                         ("R4", "范围", "测量值", "7"))
        self.assertTrue(package["内容摘要"].startswith("sha256:"))
        issuance_no = package["签发编号"]
        original_file = self.medium / "rule-package.json"
        original_file.write_text(json.dumps(package, ensure_ascii=False))

        # 签发台账已登记，档案员可补领
        status, body = http("GET", SOURCE, "/api/offline/issuances")
        self.assertIn(issuance_no, [item["签发编号"] for item in body["entry"]["items"]])

        # ---- 分厂：正式登记同名 R4（下限 4），本地规则照常待命 ----
        status, body = http("POST", BRANCH, "/api/intake/rule", {
            "规则名称": "R4", "校验类型": "范围", "阈值参数": "4", "适用字段": "行数估计",
        })
        self.assertEqual(status, 201, body)

        def trialrun_total():
            _, page = http("GET", BRANCH, "/api/trialrun?size=200")
            return page["total"]

        # ---- 缺项：文件缺 R4 的阈值，直接指出缺项，本地同名规则不能补 ----
        broken = json.loads(json.dumps(package))
        del broken["规则清单"][3]["阈值参数"]
        before = trialrun_total()
        status, body = http("POST", BRANCH, "/api/offline/trial-run", {
            "package": broken, "data": [{"测量值": 5}],
        })
        self.assertFalse(body["ok"])
        self.assertIn("R4", body["message"])
        self.assertIn("阈值", body["message"])
        self.assertIn("本地同名规则不能补", body["message"])
        self.assertEqual(trialrun_total(), before)  # 缺项未受理

        # ---- 试跑入口：一次核算，独立回执写回收件台账 ----
        status, body = http("POST", BRANCH, "/api/offline/trial-run", {
            "package": package, "data": [{"测量值": 5}], "operator": "分厂值班员",
        })
        self.assertTrue(body["ok"], body)
        first = body["entry"]["receipt"]
        self.assertEqual(first["试跑结果"], "不通过")  # 取值 5 < 下限 7
        self.assertEqual(first["签发编号"], issuance_no)
        self.assertEqual(first["实际阈值"]["R4"], "7")
        self.assertEqual(first["原试跑号"], body["entry"]["application"]["申请编号"])
        # 换班时可从原申请查到（通用台账视图）
        app_id = body["entry"]["application"]["id"]
        status, row = http("GET", BRANCH, f"/api/trialrun/{app_id}")
        self.assertEqual(row["回执"]["回执编号"], first["回执编号"])

        # ---- 受理后拔盘：同名文件更换（R4 改成下限 4）引发续办冲突 ----
        tampered = json.loads(json.dumps(package))
        tampered["规则清单"][3]["阈值参数"] = "4"
        tampered_file = self.medium / "rule-package.json"  # 新介质上的同名文件

        # 情形一：车间留存了原文件 → 按原件下限 7 续跑
        status, body = http("POST", BRANCH, "/api/offline/trial-run", {
            "package": package, "data": [{"测量值": 5}],
            "retain_original": True, "accept_only": True,
        })
        self.assertTrue(body["ok"], body)
        kept_ref = body["entry"]["application"]["申请编号"]
        self.assertEqual(body["entry"]["application"]["status"], "已受理")
        original_file.unlink()  # 结果写出前介质被拔走
        tampered_file.write_text(json.dumps(tampered, ensure_ascii=False))
        before = trialrun_total()
        status, body = http("POST", BRANCH, f"/api/offline/trial-run/{kept_ref}/continue", {
            "package": tampered,
        })
        self.assertTrue(body["ok"], body)
        self.assertIn("留存原件", body["message"])
        receipt = body["entry"]["receipt"]
        self.assertEqual(receipt["试跑结果"], "不通过")  # 按下限 7 跑到不通过
        self.assertEqual(receipt["实际阈值"]["R4"], "7")
        self.assertEqual(receipt["签发编号"], issuance_no)
        self.assertEqual(receipt["原试跑号"], kept_ref)
        self.assertEqual(trialrun_total(), before)  # 原申请不因换盘另领号
        self.assertEqual(body["entry"]["application"]["留存状态"], "办结后已释放")

        # 情形二：无留存、原件无从核实 → 等待原件，指出缺的签发件
        status, body = http("POST", BRANCH, "/api/offline/trial-run", {
            "package": package, "data": [{"测量值": 5}],
            "retain_original": False, "accept_only": True,
        })
        waiting_ref = body["entry"]["application"]["申请编号"]
        status, body = http("POST", BRANCH, f"/api/offline/trial-run/{waiting_ref}/continue", {
            "package": tampered,
        })
        self.assertFalse(body["ok"])
        self.assertIn(issuance_no, body["message"])  # 明确指出缺的是哪份签发件
        waiting = body["entry"]["application"]
        self.assertEqual(waiting["status"], "等待原件")
        self.assertIsNone(waiting["回执"])  # 用不到原版文件，这一行不能被判作通过
        status, body = http("GET", BRANCH, f"/api/offline/trial-run/{waiting_ref}/receipt")
        self.assertFalse(body["ok"])
        self.assertIn(issuance_no, body["message"])

        # 从档案员那儿补领原签发件，换回当初的签发件继续
        status, reissued = http("GET", SOURCE, f"/api/offline/issuances/{issuance_no}/package")
        self.assertEqual(status, 200)
        self.assertEqual(reissued, package)
        status, body = http("POST", BRANCH, f"/api/offline/trial-run/{waiting_ref}/continue", {
            "package": reissued,
        })
        self.assertTrue(body["ok"], body)
        receipt = body["entry"]["receipt"]
        self.assertEqual(receipt["试跑结果"], "不通过")
        self.assertEqual(receipt["实际阈值"]["R4"], "7")
        self.assertEqual(receipt["原试跑号"], waiting_ref)

        # ---- 回执已保存、值班员尚未收到答案：拔盘后仅凭该申请找回原回执 ----
        tampered_file.unlink()  # 介质再次被拔走
        status, body = http("GET", BRANCH, f"/api/offline/trial-run/{kept_ref}")
        self.assertEqual(body["entry"]["查收时刻"], "")  # 尚未查收
        status, body = http("GET", BRANCH, f"/api/offline/trial-run/{kept_ref}/receipt")
        self.assertTrue(body["ok"], body)
        recovered = body["entry"]["receipt"]
        self.assertEqual(recovered["签发编号"], issuance_no)
        self.assertEqual(recovered["实际阈值"]["R4"], "7")
        self.assertEqual(recovered["原试跑号"], kept_ref)
        self.assertEqual(recovered["试跑结果"], "不通过")
        status, body = http("GET", BRANCH, f"/api/offline/trial-run/{kept_ref}")
        self.assertNotEqual(body["entry"]["查收时刻"], "")  # 找回时登记查收

        # ---- 正式入口隔离：本地同名 R4 按下限 4 判断，正式报告只多一笔 ----
        status, body = http("POST", BRANCH, "/api/intake/dataset", {
            "数据集名称": "验收数据", "来源系统": "断网车间", "行数估计": "5",
        })
        dataset_id = body["entry"]["id"]
        status, body = http("POST", BRANCH, "/api/intake/ruleset", {
            "规则集名称": "本地验收集", "包含规则": "R4", "执行顺序": "sequential",
        })
        local_ruleset = body["entry"]["id"]
        _, page = http("GET", BRANCH, "/api/report?size=200")
        reports_before = page["total"]
        status, body = http("POST", BRANCH,
                            f"/api/pipeline/run-task?dataset_ref={dataset_id}&ruleset_id={local_ruleset}")
        self.assertTrue(body["ok"], body)
        _, page = http("GET", BRANCH, "/api/report?size=200")
        self.assertEqual(page["total"], reports_before + 1)  # 只多一笔正式结果
        formal = page["items"][-1]
        self.assertEqual(formal["通过行数"], "1")  # 正式登记的同名 R4 按下限 4 → 取值 5 通过
        # 试跑回执不受正式登记影响
        status, body = http("GET", BRANCH, f"/api/offline/trial-run/{kept_ref}/receipt")
        self.assertEqual(body["entry"]["receipt"]["实际阈值"]["R4"], "7")
        self.assertEqual(body["entry"]["receipt"]["试跑结果"], "不通过")


if __name__ == "__main__":
    unittest.main()
