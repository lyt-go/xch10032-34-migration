"""测站登记领域服务：测站档案整体升级为逐记录，编号保持原值。

同一归站引用（测站名称优先、原测站编号兜底）贯穿流量监测和测站登记，
因此两处的归站关系可互相查对。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class StationRegisterService(BaseModuleService):
    MODULE = "station_register"
    ENTITY = "测站档案"
    OPERATION_TERM = "登记启用"
    ACTION_HOLD = None
    LIST_FIELDS = ["测站编号", "测站名称", "所在流域", "测站类型", "经纬度", "设站日期", "负责人", "备注说明"]
    REQUIRED_FIELDS = ["测站编号", "测站名称", "所在流域"]
    STATUS_ORDER = ["待启用", "运行中", "维修中", "已停用", "已撤销"]
    ACTION_RULES = {"登记启用": "运行中", "开始运行": "维修中", "报修登记": "已停用", "停止运行": "已撤销"}
    NEGATIVE_ACTIONS = []

    def normalize_values(self, values: dict[str, Any]) -> dict[str, Any]:
        """原测站编号保持用户登记时的写法，仅去首尾空白。"""
        if "测站编号" in values:
            values["测站编号"] = str(values.get("测站编号") or "").strip()
        if "测站名称" in values:
            values["测站名称"] = str(values.get("测站名称") or "").strip()
        return values

    def list_entries(self, **kwargs):
        items, total = super().list_entries(**kwargs)
        return items, total

    def flow_profile(self, station_name: str) -> dict[str, Any]:
        """按同一归站引用汇总该测站的流量办理，供测站页面查对。"""
        flows = [row for row in store.rows("flow_rate")
                 if station_key("flow_rate", row) == station_name]
        return {
            "station": station_name,
            "representation": store.representation("flow_rate", station_name),
            "flow_count": len(flows),
            "flow_ids": sorted(int(row["id"]) for row in flows),
            "verified": sorted(
                int(row["id"]) for row in flows if row.get("status") == "已校核"
            ),
            "latest_status": flows[-1].get("status") if flows else None,
        }
