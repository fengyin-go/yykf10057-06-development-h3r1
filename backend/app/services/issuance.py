"""签发登记领域服务：源厂档案员台账，字段、状态和动作来自业务配置；
离线规则包每次导出即登记签发编号与内容摘要，供断网分厂补领原签发件。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class IssuanceService(BaseModuleService):
    MODULE = "issuance"
    ENTITY = "签发登记"
    OPERATION_TERM = "签发规则包"
    ACTION_HOLD = None
    LIST_FIELDS = ["签发编号", "规则集编号", "规则集名称", "签发时间", "内容摘要", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["签发编号", "规则集编号", "签发时间"]
    STATUS_ORDER = ["已签发", "已补领", "已作废"]
    ACTION_RULES = {"补领签发件": "已补领", "作废签发件": "已作废"}
    NEGATIVE_ACTIONS = ["作废签发件"]

    def _create_entry(self, values):
        entry, missing = super()._create_entry(values)
        if entry is None:
            return entry, missing
        if not str(entry.get("登记编号") or "").strip():
            entry["登记编号"] = f"ISSU-{entry['id']:04d}"
        entry.setdefault("包内容", "")
        entry.setdefault("补领记录", [])
        return entry, missing
