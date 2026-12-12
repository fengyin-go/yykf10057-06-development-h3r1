"""离线规则包纯函数契约：签发编号、规则顺序、字段、实际阈值、校验类型，
缺项直接指出且本地同名规则不能补，同名文件更换时只认可核实的原签发件。"""

import copy
import unittest

from app.services import offline


def sample_ruleset():
    return {"id": 9, "规则集名称": "设备验收规则集", "执行顺序": "sequential", "阻断策略": "fail-fast"}


def sample_rules():
    return [
        {"id": 1, "规则名称": "R1", "校验类型": "范围", "适用字段": "测量值", "阈值参数": "1"},
        {"id": 4, "规则名称": "R4", "校验类型": "范围", "适用字段": "测量值", "阈值参数": "7"},
    ]


class PackageTests(unittest.TestCase):
    def test_package_carries_runnable_orchestration(self):
        package = offline.build_package(sample_ruleset(), sample_rules(), "质控中心")
        self.assertTrue(package["签发编号"].startswith("ISSUE-9-"))
        self.assertEqual(package["执行顺序"], "sequential")
        self.assertEqual([r["顺序"] for r in package["规则清单"]], [1, 2])
        r4 = package["规则清单"][1]
        self.assertEqual(r4["规则名称"], "R4")
        self.assertEqual(r4["适用字段"], "测量值")
        self.assertEqual(r4["阈值参数"], "7")  # 实际阈值随包下发，车间不必重填
        self.assertEqual(r4["校验类型"], "范围")
        self.assertEqual(package["内容摘要"], offline.package_digest(package))

    def test_digest_changes_with_threshold(self):
        package = offline.build_package(sample_ruleset(), sample_rules(), "质控中心")
        altered = copy.deepcopy(package)
        altered["规则清单"][1]["阈值参数"] = "4"
        self.assertNotEqual(offline.package_digest(package), offline.package_digest(altered))

    def test_missing_threshold_named_directly(self):
        package = offline.build_package(sample_ruleset(), sample_rules(), "质控中心")
        del package["规则清单"][1]["阈值参数"]
        problems = offline.validate_package(package)
        self.assertEqual(problems, ["规则R4缺少实际阈值(阈值参数)"])

    def test_missing_issuance_and_ruleset_listed(self):
        problems = offline.validate_package({"规则清单": []})
        self.assertIn("规则包缺少签发编号", problems)
        self.assertIn("规则包缺少规则清单", problems)

    def test_integrity_rejects_tampered_file(self):
        package = offline.build_package(sample_ruleset(), sample_rules(), "质控中心")
        self.assertIsNone(offline.integrity_problem(package))
        package["规则清单"][1]["阈值参数"] = "4"  # 同名文件被改动
        self.assertIsNotNone(offline.integrity_problem(package))

    def test_verify_original(self):
        package = offline.build_package(sample_ruleset(), sample_rules(), "质控中心")
        issuance_no, digest = package["签发编号"], package["内容摘要"]
        self.assertTrue(offline.is_verified_original(package, issuance_no, digest))
        altered = copy.deepcopy(package)
        altered["规则清单"][1]["阈值参数"] = "4"
        self.assertFalse(offline.is_verified_original(altered, issuance_no, digest))
        other = offline.build_package(sample_ruleset(), sample_rules(), "质控中心")
        self.assertFalse(offline.is_verified_original(other, issuance_no, digest))

    def test_execute_uses_package_threshold_only(self):
        package = offline.build_package(sample_ruleset(), sample_rules(), "质控中心")
        run = offline.execute_package(package, [{"测量值": 5}])
        # R4 对取值 5 按下限 7 检查 → 不通过
        self.assertEqual(run["试跑结果"], "不通过")
        self.assertEqual(run["实际阈值"], {"R1": "1", "R4": "7"})
        self.assertEqual(run["规则顺序"], ["R1", "R4"])
        failure = run["行结果"][0]["未通过规则"][0]
        self.assertEqual(failure["规则名称"], "R4")
        self.assertEqual(failure["阈值参数"], "7")
        self.assertEqual(failure["实际值"], "5")
        # 同名规则改成下限 4 才会通过 —— 核算只认包内阈值
        altered = copy.deepcopy(package)
        altered["规则清单"][1]["阈值参数"] = "4"
        self.assertEqual(offline.execute_package(altered, [{"测量值": 5}])["试跑结果"], "通过")


if __name__ == "__main__":
    unittest.main()
