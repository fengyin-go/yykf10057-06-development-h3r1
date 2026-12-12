"""试跑申请领域服务：分厂收件台账，字段、状态和动作来自业务配置；
离线试跑：受理 → 核算 → 回执写回本台账，换班时可从原申请查到。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class TrialrunService(BaseModuleService):
    MODULE = "trialrun"
    ENTITY = "试跑申请"
    OPERATION_TERM = "受理申请"
    ACTION_HOLD = None
    LIST_FIELDS = ["申请编号", "签发编号", "内容摘要", "数据行数", "试跑结果", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["签发编号"]
    STATUS_ORDER = ["已受理", "等待原件", "已完成", "已作废"]
    ACTION_RULES = {"受理申请": "已受理", "登记等待原件": "等待原件", "办结申请": "已完成", "作废申请": "已作废"}
    NEGATIVE_ACTIONS = ["作废申请"]

    def _create_entry(self, values):
        entry, missing = super()._create_entry(values)
        if entry is None:
            return entry, missing
        if not str(entry.get("申请编号") or "").strip():
            entry["申请编号"] = f"S{entry['id']}"
        if not str(entry.get("登记编号") or "").strip():
            entry["登记编号"] = f"TRIAL-{entry['id']:04d}"
        if not str(entry.get("试跑结果") or "").strip():
            entry["试跑结果"] = "待试跑"
        if not str(entry.get("数据行数") or "").strip():
            entry["数据行数"] = "0"
        entry.setdefault("留存原件", None)
        entry.setdefault("留存状态", "未留存")
        entry.setdefault("待验数据", [])
        entry.setdefault("回执", None)
        entry.setdefault("缺件说明", "")
        entry.setdefault("冲突记录", [])
        entry.setdefault("查收时刻", "")
        return entry, missing
