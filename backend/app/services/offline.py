"""离线规则包与试跑领域服务：规则包签发、缺项检查、断网核算、续办冲突与回执恢复。

业务链路：源厂导出可运行规则包（签发登记入台账）→ 分厂试跑入口受理并核算 →
回执写回收件台账；介质被拔、同名文件更换引发续办冲突时，只认可核实的原签发件，
同名文件不能替代，本地同名规则不能补进去。
"""
from __future__ import annotations

import copy
import hashlib
import json
import time
from typing import Any
from uuid import uuid4

from app.services.rule import RuleService
from app.store import store

PACKAGE_KIND = "离线规则包"

# 规则包中每条规则必须携带的字段：缺任何一项都不能核算，也不准用本地同名规则补。
RULE_REQUIRED_FIELDS = ["规则名称", "校验类型", "适用字段", "阈值参数"]


# ---------------------------------------------------------------- 纯函数：规则包

def package_digest(package: dict[str, Any]) -> str:
    """规则包内容摘要：对除内容摘要外的全部内容做规范化哈希，用于核实原件。"""
    body = {key: value for key, value in package.items() if key != "内容摘要"}
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_package(ruleset: dict[str, Any], rules: list[dict[str, Any]], operator: str) -> dict[str, Any]:
    """把规则集编排导出为可运行规则包：签发编号、规则顺序、字段、实际阈值、校验类型。"""
    package = {
        "文件类型": PACKAGE_KIND,
        "签发编号": f"ISSUE-{ruleset.get('id', 0)}-{time.strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:6]}",
        "规则集编号": str(ruleset.get("id", "")),
        "规则集名称": ruleset.get("规则集名称", ""),
        "执行顺序": ruleset.get("执行顺序") or "sequential",
        "阻断策略": ruleset.get("阻断策略") or "fail-fast",
        "签发时间": time.strftime("%Y-%m-%d %H:%M:%S"),
        "签发人": operator,
        "规则清单": [
            {
                "顺序": index,
                "规则名称": str(rule.get("规则名称", "")),
                "校验类型": str(rule.get("校验类型", "")),
                "适用字段": str(rule.get("适用字段", "")),
                "阈值参数": str(rule.get("阈值参数", "") or ""),
            }
            for index, rule in enumerate(rules, start=1)
        ],
    }
    package["内容摘要"] = package_digest(package)
    return package


def validate_package(package: Any) -> list[str]:
    """检查规则包是否可直接运行，逐项列出缺项（规则名 + 缺的字段）。"""
    if not isinstance(package, dict):
        return ["规则包不是有效的JSON对象"]
    problems = []
    if not str(package.get("签发编号") or "").strip():
        problems.append("规则包缺少签发编号")
    rules = package.get("规则清单")
    if not isinstance(rules, list) or not rules:
        problems.append("规则包缺少规则清单")
        return problems
    for index, rule in enumerate(rules, start=1):
        rule = rule if isinstance(rule, dict) else {}
        name = str(rule.get("规则名称") or f"第{index}项")
        for field in RULE_REQUIRED_FIELDS:
            label = "实际阈值(阈值参数)" if field == "阈值参数" else field
            if not str(rule.get(field) or "").strip():
                problems.append(f"规则{name}缺少{label}")
    return problems


def integrity_problem(package: dict[str, Any]) -> str | None:
    """文件自带摘要与内容不符即被改动过，不能当作签发件。"""
    embedded = str(package.get("内容摘要") or "").strip()
    if not embedded:
        return "规则包缺少内容摘要，无法核实完整性"
    if embedded != package_digest(package):
        return "规则包内容摘要与内容不符，文件已被改动"
    return None


def is_verified_original(package: Any, issuance_no: str, digest: str) -> bool:
    """核实一份文件是否就是受理时登记的那份签发件。"""
    return (
        isinstance(package, dict)
        and str(package.get("签发编号") or "") == issuance_no
        and integrity_problem(package) is None
        and package_digest(package) == digest
    )


def execute_package(package: dict[str, Any], data_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """按规则包实际核算待验数据；只用包内规则与阈值，与正式登记中的同名规则无关。"""
    rules = sorted(package["规则清单"], key=lambda item: item.get("顺序", 0))
    row_results = []
    for row_no, row in enumerate(data_rows, start=1):
        failures = []
        for rule in rules:
            threshold = RuleService._parse_threshold(str(rule["阈值参数"]))
            passed = RuleService._simulate_check(row, rule["适用字段"], rule["校验类型"], threshold)
            if not passed:
                failures.append({
                    "规则名称": rule["规则名称"],
                    "校验类型": rule["校验类型"],
                    "适用字段": rule["适用字段"],
                    "阈值参数": str(rule["阈值参数"]),
                    "实际值": str(row.get(rule["适用字段"], "")),
                })
        row_results.append({
            "行号": row_no,
            "判定": "通过" if not failures else "不通过",
            "未通过规则": failures,
        })
    overall = "通过" if all(item["判定"] == "通过" for item in row_results) else "不通过"
    return {
        "规则顺序": [rule["规则名称"] for rule in rules],
        "实际阈值": {rule["规则名称"]: str(rule["阈值参数"]) for rule in rules},
        "数据行数": len(data_rows),
        "试跑结果": overall,
        "行结果": row_results,
    }


# ---------------------------------------------------------------- 台账读写

def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _find_application(rows: list[dict[str, Any]], app_ref: str) -> dict[str, Any] | None:
    return next(
        (row for row in rows if str(row.get("申请编号", "")) == str(app_ref)), None
    )


def public_application(entry: dict[str, Any]) -> dict[str, Any]:
    """收件台账对外视图：不含留存原件全文，只标注留存状态。"""
    return {
        "id": entry.get("id"),
        "申请编号": entry.get("申请编号"),
        "签发编号": entry.get("签发编号"),
        "内容摘要": entry.get("内容摘要"),
        "数据行数": entry.get("数据行数"),
        "试跑结果": entry.get("试跑结果"),
        "登记编号": entry.get("登记编号"),
        "负责人": entry.get("负责人"),
        "附注": entry.get("附注"),
        "status": entry.get("status"),
        "pending": entry.get("pending"),
        "abnormal": entry.get("abnormal"),
        "留存状态": entry.get("留存状态", "未留存"),
        "待验数据": entry.get("待验数据", []),
        "缺件说明": entry.get("缺件说明", ""),
        "冲突记录": entry.get("冲突记录", []),
        "查收时刻": entry.get("查收时刻", ""),
        "回执": entry.get("回执"),
    }


def issue_rule_package(ruleset_id: int, operator: str = "质控中心") -> dict[str, Any] | None:
    """导出规则集为可运行规则包，并把签发件登记进档案台账（供补领）。"""
    from app.services import service_for

    info = service_for("ruleset").get_ruleset_pipeline(ruleset_id)
    if not info.get("found"):
        return None
    rules = info.get("rules", [])
    if not rules:
        return None
    package = build_package(info["ruleset"], rules, operator)
    with store.edit("issuance"):
        rows = store.rows("issuance")
        issue_id = _next_id(rows)
        rows.append({
            "id": issue_id,
            "签发编号": package["签发编号"],
            "规则集编号": str(ruleset_id),
            "规则集名称": info["ruleset"].get("规则集名称", ""),
            "签发时间": package["签发时间"],
            "内容摘要": package["内容摘要"],
            "登记编号": f"ISSU-{issue_id:04d}",
            "负责人": operator,
            "生效版本": "1.0",
            "附注": "离线规则包签发",
            "status": "已签发",
            "pending": False,
            "abnormal": False,
            "包内容": json.dumps(package, ensure_ascii=False),
            "补领记录": [],
        })
    return package


def find_issued_package(issuance_no: str, operator: str = "档案员") -> dict[str, Any] | None:
    """按签发编号补领原签发件；补领动作登记到签发台账。"""
    with store.edit("issuance"):
        entry = next(
            (row for row in store.rows("issuance")
             if str(row.get("签发编号", "")) == str(issuance_no) and row.get("status") != "已作废"),
            None,
        )
        if entry is None or not str(entry.get("包内容") or "").strip():
            return None
        entry.setdefault("补领记录", []).append({"时间": _now(), "经办": operator})
        return json.loads(entry["包内容"])


def list_issuances() -> list[dict[str, Any]]:
    """档案员签发台账（不含包内容全文）。"""
    return [
        {key: value for key, value in row.items() if key != "包内容"}
        for row in store.rows("issuance")
    ]


# ---------------------------------------------------------------- 试跑受理与续办

def _execute_and_record(entry: dict[str, Any], package: dict[str, Any], data_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """核算并把回执写回收件台账；办结后按车间约定释放留存原件。"""
    run = execute_package(package, data_rows)
    receipt = {
        "回执编号": f"RCPT-{entry['申请编号']}",
        "原试跑号": entry["申请编号"],
        "签发编号": package["签发编号"],
        "内容摘要": package_digest(package),
        **run,
        "生成时间": _now(),
    }
    entry["回执"] = receipt
    entry["试跑结果"] = run["试跑结果"]
    entry["status"] = "已完成"
    entry["pending"] = False
    entry["abnormal"] = run["试跑结果"] != "通过"
    entry["缺件说明"] = ""
    if entry.get("留存原件") is not None:
        entry["留存原件"] = None
        entry["留存状态"] = "办结后已释放"
    return receipt


def accept_trial(
    package: Any,
    data_rows: list[dict[str, Any]],
    *,
    retain_original: bool = True,
    accept_only: bool = False,
    operator: str = "分厂值班员",
) -> dict[str, Any]:
    """试跑入口：受理规则包与待验数据；缺项直接指出，本地同名规则不能补进去。"""
    problems = validate_package(package)
    if problems:
        return {
            "ok": False,
            "message": "规则包缺项：" + "；".join(problems) + "。本地同名规则不能补进去，请向质控中心重新领取签发件。",
            "missing": problems,
        }
    integrity = integrity_problem(package)
    if integrity:
        return {"ok": False, "message": integrity}
    if not data_rows:
        return {"ok": False, "message": "待验数据为空，无法试跑"}

    digest = package_digest(package)
    with store.edit("trialrun"):
        rows = store.rows("trialrun")
        app_id = _next_id(rows)
        entry = {
            "id": app_id,
            "申请编号": f"S{app_id}",
            "签发编号": package["签发编号"],
            "内容摘要": digest,
            "数据行数": str(len(data_rows)),
            "试跑结果": "待试跑",
            "登记编号": f"TRIAL-{app_id:04d}",
            "负责人": operator,
            "生效版本": "1.0",
            "附注": "试跑入口受理",
            "status": "已受理",
            "pending": True,
            "abnormal": False,
            "留存原件": copy.deepcopy(package) if retain_original else None,
            "留存状态": "留存中" if retain_original else "未留存",
            "待验数据": copy.deepcopy(data_rows),
            "回执": None,
            "缺件说明": "",
            "冲突记录": [],
            "查收时刻": "",
        }
        rows.append(entry)
        if accept_only:
            return {
                "ok": True,
                "message": f"试跑申请{entry['申请编号']}已受理，待核算",
                "application": public_application(entry),
            }
        receipt = _execute_and_record(entry, package, data_rows)
        return {
            "ok": True,
            "message": f"试跑申请{entry['申请编号']}已办结：{receipt['试跑结果']}",
            "application": public_application(entry),
            "receipt": receipt,
        }


def continue_trial(
    app_ref: str,
    package: Any,
    data_rows: list[dict[str, Any]] | None = None,
    *,
    operator: str = "分厂值班员",
) -> dict[str, Any]:
    """用原申请号续办：同名文件更换只认可核实的原签发件；原件无从核实则等待原件。"""
    with store.edit("trialrun"):
        entry = _find_application(store.rows("trialrun"), app_ref)
        if entry is None:
            return {"ok": False, "message": f"试跑申请{app_ref}不存在"}
        if entry.get("status") == "已完成" and entry.get("回执"):
            return {
                "ok": True,
                "message": f"试跑申请{app_ref}已办结，返回原回执",
                "application": public_application(entry),
                "receipt": entry["回执"],
            }
        rows_to_check = data_rows or entry.get("待验数据") or []
        if not rows_to_check:
            return {"ok": False, "message": "待验数据为空，无法试跑"}

        issuance_no = str(entry.get("签发编号", ""))
        digest = str(entry.get("内容摘要", ""))

        # 1) 呈交的就是原签发件（含补领回来的签发件）→ 直接续跑。
        if is_verified_original(package, issuance_no, digest):
            receipt = _execute_and_record(entry, package, rows_to_check)
            return {
                "ok": True,
                "message": f"签发件{issuance_no}核实通过，试跑申请{app_ref}已办结：{receipt['试跑结果']}",
                "application": public_application(entry),
                "receipt": receipt,
            }

        # 2) 同名文件更换 → 登记续办冲突，原申请不另领号。
        conflict = {
            "时间": _now(),
            "呈交签发编号": str(package.get("签发编号", "")) if isinstance(package, dict) else "",
            "呈交摘要": package_digest(package) if isinstance(package, dict) else "",
            "说明": "呈交文件与受理登记的签发件不符（同名文件更换），不能替代原签发件",
        }
        entry.setdefault("冲突记录", []).append(conflict)

        # 3) 留存原件仍可核实 → 按原签发件继续运行。
        retained = entry.get("留存原件")
        if retained is not None and is_verified_original(retained, issuance_no, digest):
            receipt = _execute_and_record(entry, retained, rows_to_check)
            entry["附注"] = "同名文件与签发件不符，已按留存原件续办"
            return {
                "ok": True,
                "message": f"呈交文件与签发件{issuance_no}不符，已按留存原件继续试跑：{receipt['试跑结果']}",
                "application": public_application(entry),
                "receipt": receipt,
            }

        # 4) 原件无从核实 → 保留原申请、停在等待原件，指出缺的是哪份签发件；
        #    用不到原版文件，这一行不能被判作通过。
        entry["status"] = "等待原件"
        entry["pending"] = True
        entry["abnormal"] = True
        entry["试跑结果"] = "等待原件"
        entry["缺件说明"] = (
            f"缺少签发件{issuance_no}（内容摘要{digest}）；"
            "同名文件不能替代，需从档案员处补领原签发件后续办"
        )
        return {
            "ok": False,
            "message": f"原件无从核实：{entry['缺件说明']}",
            "application": public_application(entry),
        }


def get_application(app_ref: str) -> dict[str, Any] | None:
    """换班时按原申请号查收件台账。"""
    entry = _find_application(store.rows("trialrun"), app_ref)
    return public_application(entry) if entry else None


def get_receipt(app_ref: str) -> dict[str, Any]:
    """仅凭原申请找回原回执；查收时刻在找回时登记。"""
    with store.edit("trialrun"):
        entry = _find_application(store.rows("trialrun"), app_ref)
        if entry is None:
            return {"ok": False, "message": f"试跑申请{app_ref}不存在"}
        receipt = entry.get("回执")
        if not receipt:
            note = entry.get("缺件说明") or "尚未生成回执"
            return {
                "ok": False,
                "message": f"试跑申请{app_ref}：{note}",
                "application": public_application(entry),
            }
        if not entry.get("查收时刻"):
            entry["查收时刻"] = _now()
        return {
            "ok": True,
            "message": f"已找回试跑申请{app_ref}的原回执",
            "application": public_application(entry),
            "receipt": receipt,
        }
