"""流量监测领域服务：逐记录存储按测站切换，新旧入口兼容既有施测单。

编号不是身份：施测单上的原测站名称（没有名称时用原测站编号）才决定归站引用，
因此南桥 8 号与东桥 8 号即使编号相同也不会互相串站。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import station_key, store


class FlowRateService(BaseModuleService):
    MODULE = "flow_rate"
    ENTITY = "流量数据"
    OPERATION_TERM = "施测登记"
    ACTION_HOLD = None
    REQUIRED_FIELDS = ["关联测站", "流量值", "流速"]
    STATUS_ORDER = ["待施测", "已施测", "已校核", "需重测"]
    ACTION_RULES = {
        "施测登记": "已施测", "施测": "已施测",
        "录入数据": "已校核", "校核": "已校核", "校核成功": "已校核",
        "校核确认": "需重测", "申请重测": "待施测", "复测": "待施测",
    }
    NEGATIVE_ACTIONS = []

    # 按测站执行、而不是按单条记录执行的动作；不进入普通状态流转。
    STORAGE_ACTIONS = {
        "切换逐记录": "switch_station",
        "切换": "switch_station",
        "升级": "switch_station",
        "切换核对": "verify_station",
        "核对": "verify_station",
        "回退旧表示": "rollback_station",
        "回退": "rollback_station",
        "退回旧表示": "rollback_station",
        "撤回": "rollback_station",
    }

    STATION_FIELDS = ("关联测站", "测站名称", "测站")
    CODE_FIELDS = ("关联测站编号", "测站编号", "原测站编号")
    LIST_FIELDS = [
        "关联测站", "流量值", "流速", "关联测站编号",
        "施测单号", "断面面积", "测验方法", "测验人", "测验日期", "备注说明",
    ]
    EXTRA_FIELDS: list[str] = []

    def normalize_values(self, values: dict[str, Any]) -> dict[str, Any]:
        """把名称/原编号统一到同一归站引用，兼容旧施测单只写编号的情形。"""
        ref = next(
            (str(values[field]).strip() for field in self.STATION_FIELDS
             if str(values.get(field) or "").strip()),
            "",
        )
        code = next(
            (str(values[field]).strip() for field in self.CODE_FIELDS
             if str(values.get(field) or "").strip()),
            "",
        )
        name, number = store.canonical_station(ref, code)
        if name:
            values["关联测站"] = name
            if number and not str(values.get("关联测站编号") or "").strip():
                values["关联测站编号"] = number
        elif ref:
            # 无法唯一辨认时保留原值，绝不按编号把记录改归另一站。
            values["关联测站"] = ref
        elif code:
            # 编号重复或无法辨认时：不能唯一归站，交给必填校验拒绝，绝不猜站。
            values["关联测站"] = ""
        return values

    def station_of(self, entry: dict[str, Any]) -> str:
        return station_key(self.MODULE, entry)

    def list_station_rows(self, station: str) -> list[dict[str, Any]]:
        """按归站引用取该站全部施测单，编号按站内顺序（1 起）。"""
        rows = [row for row in store.rows(self.MODULE)
                if station_key(self.MODULE, row) == station]
        return sorted(rows, key=lambda row: int(row["id"]))

    def get_entry_scoped(self, entry_id: int, station: str | None = None):
        """带测站时按该站的施测单号查找，兼容「南桥 8 号」这类旧称法。

        优先命中旧施测单自带的原编号；没有原编号时按站内顺序（1 起）。
        """
        if not station:
            return self.get_entry(entry_id)
        rows = self.list_station_rows(station)
        for row in rows:
            serial = str(row.get("施测单号") or "").strip()
            if serial and serial.isdigit() and int(serial) == entry_id:
                return self.decorate(row)
        if 1 <= entry_id <= len(rows):
            return self.decorate(rows[entry_id - 1])
        return None

    def run_action_scoped(
        self, entry_id: int, action: str, station: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        if station:
            entry = self.get_entry_scoped(entry_id, station)
            if entry is None:
                return None, f"{station} 没有第 {entry_id} 号施测单"
            if action in self.STORAGE_ACTIONS:
                return self.run_action(int(entry["id"]), action)
            return super().run_action(int(entry["id"]), action)
        return self.run_action(entry_id, action)

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action in self.STORAGE_ACTIONS:
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            key = self.station_of(entry)
            result = getattr(store, self.STORAGE_ACTIONS[action])(self.MODULE, key)
            updated = store.find(self.MODULE, entry_id)
            return (updated if result["ok"] else None), result["message"]
        return super().run_action(entry_id, action)
