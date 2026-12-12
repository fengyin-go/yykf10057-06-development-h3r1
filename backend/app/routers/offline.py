"""离线规则包与试跑端点：规则包导出/补领、试跑入口、续办冲突处理、回执找回。

源厂（质控中心）导出可运行规则包并登记签发台账；断网分厂从试跑入口受理，
核算结果写回收件台账；介质更换引发续办冲突时，只认可核实的原签发件。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app.schemas import ActionResult
from app.services import offline

router = APIRouter(prefix="/api/offline", tags=["离线规则包"])


def package_file(package: dict[str, Any]) -> Response:
    """规则包以下载文件形式下发，中文保持可读，车间可直接核对。"""
    content = json.dumps(package, ensure_ascii=False, indent=2)
    return Response(
        content=content,
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="rule-package-{package["签发编号"]}.json"'
        },
    )


class TrialRunPayload(BaseModel):
    package: dict[str, Any] = Field(description="离线规则包文件内容")
    data: list[dict[str, Any]] = Field(min_length=1, description="待验数据行")
    retain_original: bool = Field(default=True, description="办结前留存原签发件")
    accept_only: bool = Field(default=False, description="仅受理不核算")
    operator: str = Field(default="分厂值班员", description="经办人")


class ContinuePayload(BaseModel):
    package: dict[str, Any] = Field(description="续办时呈交的规则包文件内容")
    data: list[dict[str, Any]] = Field(default_factory=list, description="待验数据行，缺省用受理时登记的数据")
    operator: str = Field(default="分厂值班员", description="经办人")


def _result(payload: dict[str, Any]) -> ActionResult:
    return ActionResult(
        ok=bool(payload.get("ok")),
        message=str(payload.get("message", "")),
        entry={key: value for key, value in payload.items() if key not in ("ok", "message")},
    )


@router.get("/rule-package")
def export_rule_package(
    ruleset_id: int = Query(..., ge=1, description="规则集ID"),
    operator: str = Query(default="质控中心", description="签发人"),
) -> Response:
    """离线规则包导出：下载可实际运行的规则集编排文件。

    文件含签发编号、规则顺序、适用字段、实际阈值、校验类型和内容摘要；
    每次导出登记一条签发台账，断网分厂可凭签发编号补领原签发件。
    """
    package = offline.issue_rule_package(ruleset_id, operator)
    if package is None:
        raise HTTPException(404, f"规则集 {ruleset_id} 不存在或无有效规则")
    return package_file(package)


@router.get("/issuances")
def list_issuances() -> ActionResult:
    """签发台账：源厂档案员掌握的全部签发编号与内容摘要。"""
    return ActionResult(ok=True, message="签发台账", entry={"items": offline.list_issuances()})


@router.get("/issuances/{issuance_no}/package")
def reissue_package(
    issuance_no: str,
    operator: str = Query(default="档案员", description="经办人"),
) -> Response:
    """补领原签发件：按签发编号取回当初签发的规则包原文。"""
    package = offline.find_issued_package(issuance_no, operator)
    if package is None:
        raise HTTPException(404, f"签发件 {issuance_no} 不存在或已作废")
    return package_file(package)


@router.post("/trial-run")
def trial_run(payload: TrialRunPayload) -> ActionResult:
    """试跑入口：选择规则包文件和待验数据，实际核算一次，回执写回收件台账。

    文件缺阈值等缺项时直接指出缺哪条规则的哪一项；本地同名规则不能补进去。
    """
    result = offline.accept_trial(
        payload.package,
        payload.data,
        retain_original=payload.retain_original,
        accept_only=payload.accept_only,
        operator=payload.operator,
    )
    return _result(result)


@router.post("/trial-run/{app_ref}/continue")
def continue_trial(app_ref: str, payload: ContinuePayload) -> ActionResult:
    """用原申请号续办试跑：同名文件更换只认可核实的原签发件。

    原件仍可核实就按原阈值继续运行；原件无从核实则保留原申请、停在等待原件，
    并指出缺的是哪份签发件；用不到原版文件时数据行不能被判作通过。
    """
    result = offline.continue_trial(
        app_ref, payload.package, payload.data or None, operator=payload.operator
    )
    return _result(result)


@router.get("/trial-run/{app_ref}")
def trial_application(app_ref: str) -> ActionResult:
    """按原申请号查收件台账：换班时可从原申请查到试跑结果与回执。"""
    application = offline.get_application(app_ref)
    if application is None:
        raise HTTPException(404, f"试跑申请 {app_ref} 不存在")
    return ActionResult(ok=True, message="试跑申请详情", entry=application)


@router.get("/trial-run/{app_ref}/receipt")
def trial_receipt(app_ref: str) -> ActionResult:
    """找回原回执：回执已保存但值班员尚未收到答案时，仅凭该申请取回。"""
    return _result(offline.get_receipt(app_ref))
