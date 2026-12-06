"""Durable module records with a gradual per-record storage upgrade.

两种表示并存：

* ``modules.records`` —— 旧的整模块 JSON 表示，继续兼容既有施测单与测站编号查询；
* ``module_records`` —— 逐条写入的记录表示，按模块 + 全局 id 一行一条。

逐个测站的存储表示记录在 ``module_stations`` 中。读取时两个来源按同一 id 合并，
同一笔业务只返回一份读数；回退旧表示时把逐记录行同步回旧表示，逐记录行仍保留，
因此回退后的确认与登记记录仍可查，而水情链路不会同时采用新旧两份读数。
"""

from __future__ import annotations

from contextlib import closing, contextmanager
from contextvars import ContextVar
import copy
import json
import os
from pathlib import Path
import sqlite3

from app.config import settings
from app.seed import SEED_ROWS

LEGACY = "legacy"
RECORD = "record"

DUAL_MODULES = set(settings.dual_storage_modules)
DEFAULT_REPRESENTATION = {
    "flow_rate": settings.flow_rate_default_representation,
    "station_register": settings.station_register_default_representation,
}


def station_key(module: str, row: dict) -> str:
    """归站引用：按原测站辨认，编号重复时以测站名称为准。

    ``flow_rate`` 优先用 ``关联测站``（原测站名称），其次才是测站编号；
    ``station_register`` 优先用 ``测站名称``。因此两个测站编号相同时，
    施测记录仍按原站名称归站，不会因为编号相同而归到另一站。
    """
    if module == "station_register":
        name = str(row.get("测站名称") or "").strip()
        code = _normalize_code(row.get("测站编号"))
    elif module == "flow_rate":
        name = str(row.get("关联测站") or "").strip()
        code = _normalize_code(row.get("关联测站编号"))
    else:
        name = str(row.get("关联测站") or row.get("测站名称") or "").strip()
        code = _normalize_code(row.get("关联测站编号") or row.get("测站编号"))
    if name:
        return name
    if code:
        return f"#{code}"
    return f"id:{row.get('id')}"


def _normalize_code(value) -> str:
    """测站编号按原写法比较：只去首尾空白、大小写不敏感，不去前导零。

    ``STAT-8`` 与 ``STAT-008`` 是两个不同编号，绝不能因为数值相近就并站。
    """
    return str(value or "").strip().casefold()


def _code_matches(left, right) -> bool:
    """原测站编号比较：空白与大小写之外必须完全一致。"""
    a, b = str(left or "").strip(), str(right or "").strip()
    if not a or not b:
        return False
    return a.casefold() == b.casefold()


def default_representation(module: str) -> str:
    return DEFAULT_REPRESENTATION.get(module, LEGACY)


def _flow_serial(row: dict):
    """旧施测单若自带站内「施测单号/测次」，按原编号排序；否则按记录 id。"""
    for field in ("施测单号", "测次", "施测编号", "原施测单编号"):
        raw = str(row.get(field) or "").strip()
        if raw.isdigit():
            return int(raw)
    return None


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS module_records ("
                "module TEXT NOT NULL, station_key TEXT NOT NULL, id INTEGER NOT NULL, "
                "representation TEXT NOT NULL, data TEXT NOT NULL, "
                "PRIMARY KEY (module, station_key, id))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS module_stations ("
                "module TEXT NOT NULL, station_key TEXT NOT NULL, "
                "representation TEXT NOT NULL, updated_at TEXT NOT NULL, "
                "PRIMARY KEY (module, station_key))"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )
        self._import_legacy_rows()

    # ---- 连接与基础读写 ----

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def _import_legacy_rows(self):
        """把既有施测单/测站编号登记的旧表示行补进逐记录表。

        仅补缺，不覆盖逐记录表中已经升级后的行；可重复执行。
        """
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for module in DUAL_MODULES:
                rows = self._read_blob(db, module)
                for row in rows:
                    if "id" not in row:
                        continue
                    db.execute(
                        "INSERT OR IGNORE INTO module_records "
                        "(module, station_key, id, representation, data) VALUES (?,?,?,?,?)",
                        (
                            module,
                            station_key(module, row),
                            int(row["id"]),
                            default_representation(module),
                            json.dumps(row, ensure_ascii=False),
                        ),
                    )

    @staticmethod
    def _read_blob(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    @staticmethod
    def _read_records(db, module):
        rows = []
        for (encoded,) in db.execute(
            "SELECT data FROM module_records WHERE module=? "
            "ORDER BY id, station_key", (module,)
        ):
            rows.append(json.loads(encoded))
        return rows

    @staticmethod
    def read(db, module):
        """旧入口：直接读取旧的整模块表示，供兼容排查使用。"""
        return Store._read_blob(db, module)

    def _policy(self, db, module, key, cache=None):
        if module not in DUAL_MODULES:
            return LEGACY
        if cache is not None and key in cache:
            return cache[key]
        row = db.execute(
            "SELECT representation FROM module_stations WHERE module=? AND station_key=?",
            (module, key),
        ).fetchone()
        value = row[0] if row else default_representation(module)
        if cache is not None:
            cache[key] = value
        return value

    def representation(self, module: str, key: str) -> str:
        """查询某测站在该模块上的当前存储表示。"""
        with closing(self.connect()) as db:
            return self._policy(db, module, key)

    def _merge(self, db, module, blob_rows=None, record_rows=None, policy_cache=None):
        """合并新旧两种表示：同一测站 + 同一编号只取一份。

        以「归站引用 + 编号」为键，两个测站即便编号相同也不会互相覆盖；
        同一笔业务在新旧表示中只有一份读数。
        """
        if blob_rows is None:
            blob_rows = self._read_blob(db, module)
        if record_rows is None:
            record_rows = [] if module not in DUAL_MODULES else self._read_records(db, module)
        chosen: dict[tuple[str, int], dict] = {}
        for row in blob_rows:
            if "id" not in row:
                continue
            chosen[(station_key(module, row), int(row["id"]))] = row
        if module in DUAL_MODULES:
            for row in record_rows:
                if "id" not in row:
                    continue
                row_key = (station_key(module, row), int(row["id"]))
                if row_key in chosen:
                    station = row_key[0]
                    if self._policy(db, module, station, policy_cache) == RECORD:
                        chosen[row_key] = row
                    # 旧表示优先时保留旧表示行；逐记录行仅作为缺行时的回退来源。
                elif self._policy(db, module, row_key[0], policy_cache) == RECORD:
                    # 切到逐记录后新增的记录只在新表里，属于正常增量。
                    chosen[row_key] = row
                # 旧表示测站的历史逐记录副本不生效，避免新旧两份读数同时出现。
        return [chosen[row_key] for row_key in sorted(chosen, key=lambda item: (item[1], item[0]))]

    # ---- 模块读取 ----

    def rows(self, module):
        active = self.active.get()
        if active:
            if active.module == module:
                return active.merged
            return self._merge(active.db, module)
        with closing(self.connect()) as db:
            return self._merge(db, module)

    def find(self, module, entry_id):
        """按记录 id 查找；``找到列表`` 时优先返回该站当前表示的那一份。"""
        entry_id = int(entry_id)
        rows = self.rows(module)
        matches = [row for row in rows if int(row.get("id", -1)) == entry_id]
        return matches[0] if matches else None

    def find_all(self, module, entry_id):
        """返回同一 id 在新旧两种表示中的所有副本（切换核对与回退用）。"""
        entry_id = int(entry_id)
        return [row for row in self.rows(module) if int(row.get("id", -1)) == entry_id]

    def module_names(self):
        return sorted(SEED_ROWS)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key in self.module_names():
                rows = self._merge(db, key)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}

    # ---- 跨模块查询方法 ----

    def cross_query(self, *modules: str) -> dict[str, list[dict]]:
        """批量加载多个模块的数据，返回 {模块名: [记录, ...]}（已按新旧表示去重）。"""
        return {module: self.rows(module) for module in modules}

    def find_by_field(self, module: str, field: str, value: str) -> list[dict]:
        """按字段名和值在指定模块中查找匹配记录。"""
        return [r for r in self.rows(module) if r.get(field) == value]

    def stations_by_basin(self) -> dict[str, list[dict]]:
        """按所在流域对所有测站分组，返回 {流域名: [测站记录, ...]}。"""
        basins: dict[str, list[dict]] = {}
        for st in self.rows("station_register"):
            basin = st.get("所在流域", "未知流域")
            basins.setdefault(basin, []).append(st)
        return basins

    def chain_data(self, chain: str) -> dict[str, list[dict]]:
        """根据链路标识加载关联数据；合并后的数据不会重复计读数。"""
        chains: dict[str, list[str]] = {
            "hydrology": [
                "station_register", "water_level", "flow_rate",
                "rainfall_monitor", "flood_warning", "report_telegram",
            ],
            "water_quality": ["water_quality", "pollution_event", "basin_survey"],
            "sediment": ["sediment_test", "flow_rate", "water_resource", "station_register"],
            "reservoir": ["reservoir_oper", "water_level", "flood_warning", "station_register"],
            "groundwater": ["groundwater_level", "water_resource", "expend_budget"],
            "management": ["instrument_calib", "emergency_drill", "hydrology_archive", "public_service"],
        }
        modules = chains.get(chain, [])
        return self.cross_query(*modules)

    # ---- 事务：服务层在快照上校验，提交时按表示路由写入 ----

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            blob_rows = self._read_blob(db, module)
            record_rows = [] if module not in DUAL_MODULES else self._read_records(db, module)
            merged = self._merge(db, module, blob_rows, record_rows)
            txn = _Transaction(
                db=db,
                module=module,
                merged=merged,
                blob_rows=blob_rows,
                record_rows=record_rows,
                snapshot={
                    self._row_key(module, r): copy.deepcopy(r) for r in merged
                },
            )
            token = self.active.set(txn)
            try:
                yield
                self._commit(txn)
            finally:
                self.active.reset(token)

    @staticmethod
    def _row_key(module, row):
        return (station_key(module, row), int(row["id"]))

    def _commit(self, txn: "_Transaction"):
        module = txn.module
        blob_by_key = {self._row_key(module, r): copy.deepcopy(r) for r in txn.blob_rows}
        record_by_key = {self._row_key(module, r): copy.deepcopy(r) for r in txn.record_rows}
        blob_order = [self._row_key(module, r) for r in txn.blob_rows]
        seen: set[tuple[str, int]] = set()
        blob_dirty = False
        policy_cache: dict[str, str] = {}
        record_upserts: list[dict] = []

        for row in txn.merged:
            if "id" not in row:
                continue
            key = self._row_key(module, row)
            seen.add(key)
            station = key[0]
            data = dict(row)
            previous = txn.snapshot.get(key)
            changed = previous is None or previous != data
            if module not in DUAL_MODULES:
                if changed or key not in blob_by_key:
                    blob_by_key[key] = data
                    if key not in blob_order:
                        blob_order.append(key)
                    blob_dirty = True
                continue
            policy = self._policy(txn.db, module, station, policy_cache)
            if policy == RECORD:
                if changed or key not in record_by_key:
                    record_upserts.append(dict(data, _repr=RECORD))
            else:
                if changed or key not in blob_by_key:
                    blob_by_key[key] = data
                    if key not in blob_order:
                        blob_order.append(key)
                    blob_dirty = True
                # 旧表示优先时同步逐记录副本，后续再切换核对时两边一致。
                if changed or key not in record_by_key:
                    record_upserts.append(dict(data, _repr=LEGACY))

        for key in txn.snapshot.keys() - seen:
            if key in blob_by_key:
                del blob_by_key[key]
                blob_dirty = True
            if key in record_by_key:
                txn.db.execute(
                    "DELETE FROM module_records WHERE module=? AND station_key=? AND id=?",
                    (module, key[0], key[1]),
                )

        if blob_dirty:
            ordered = [blob_by_key[key] for key in blob_order if key in blob_by_key]
            txn.db.execute(
                "UPDATE modules SET records=? WHERE name=?",
                (json.dumps(ordered, ensure_ascii=False), module),
            )
        for row in record_upserts:
            representation = row.pop("_repr")
            payload = json.dumps(row, ensure_ascii=False)
            txn.db.execute(
                "INSERT INTO module_records "
                "(module, station_key, id, representation, data) VALUES (?,?,?,?,?) "
                "ON CONFLICT(module, station_key, id) DO UPDATE SET "
                "representation=excluded.representation, data=excluded.data",
                (module, station_key(module, row), int(row["id"]), representation, payload),
            )

    # ---- 存储升级 / 回退 / 切换核对 ----

    def _station_rows(self, db, module, key):
        """返回某测站在合并视图中属于它的全部行。"""
        return [row for row in self._merge(db, module) if station_key(module, row) == key]

    def _station_conflicts(self, db, module, key):
        """比较同一测站在新旧两种表示中的公共记录，返回不一致明细。

        切换之后新增的记录只存在于当前表示，属于正常增量，不算切换冲突；
        只有同一笔业务在新旧表示中读数不一致（字段或归站不同）才需要回退。
        """
        blob_rows = {
            int(r["id"]): r
            for r in self._read_blob(db, module)
            if station_key(module, r) == key and int(r.get("id", -1)) >= 0
        }
        record_rows = {
            int(r["id"]): r
            for r in self._read_records(db, module)
            if station_key(module, r) == key and int(r.get("id", -1)) >= 0
        } if module in DUAL_MODULES else {}
        conflicts = []
        for rid in sorted(set(blob_rows) & set(record_rows)):
            old = blob_rows[rid]
            new = record_rows[rid]
            if station_key(module, old) != station_key(module, new):
                conflicts.append({"id": rid, "reason": "同一编号归到了不同测站",
                                  "legacy_station": station_key(module, old),
                                  "record_station": station_key(module, new)})
                continue
            diffs = [
                field for field in set(old) | set(new)
                if old.get(field) != new.get(field)
            ]
            if diffs:
                conflicts.append({
                    "id": rid,
                    "reason": "新旧表示字段不一致",
                    "fields": sorted(diffs),
                    "legacy_status": old.get("status"),
                    "record_status": new.get("status"),
                })
        return conflicts

    def station_report(self, module: str, key: str) -> dict:
        """单站核对明细；传入原测站编号时会先归一为原测站名称。"""
        raw = str(key or "").strip()
        resolved, _, error = self.resolve_station(module, raw)
        if resolved is not None and not error and error != "缺少测站或测站编号":
            key = resolved
        elif raw:
            key = raw
        with closing(self.connect()) as db:
            rows = self._station_rows(db, module, key)
            policy = self._policy(db, module, key)
            conflicts = self._station_conflicts(db, module, key)
        return {
            "module": module,
            "station": key,
            "representation": policy,
            "rows": len(rows),
            "statuses": {
                status: sum(1 for row in rows if row.get("status") == status)
                for status in sorted({str(row.get("status")) for row in rows})
            },
            "conflicts": conflicts,
            "ids": sorted(int(row["id"]) for row in rows),
        }

    def _in_first_batch(self, module: str, key: str) -> bool:
        if module != "flow_rate":
            return True
        raw = os.environ.get(settings.flow_upgrade_batch_env)
        batch = [item.strip() for item in raw.split(",") if item.strip()] if raw \
            else list(settings.flow_upgrade_first_batch)
        return any(alias and alias in key for alias in batch)

    def resolve_station(self, module: str, ref: str | None, code: str | None = None):
        """按测站名称或原测站编号辨认测站，返回 (归站引用, 测站行, 错误信息)。

        编号重复时只按编号无法辨认，必须同时给出测站名称；绝不按数值编号
        把记录归到另一站。
        """
        ref = str(ref or "").strip()
        code = str(code or "").strip()
        stations = self.rows("station_register")
        exact = []
        if ref:
            exact = [st for st in stations
                     if str(st.get("测站名称") or "").strip() == ref]
            if not exact:
                exact = [st for st in stations
                         if _code_matches(st.get("测站编号"), ref)]
        if not exact and code:
            exact = [st for st in stations
                     if _code_matches(st.get("测站编号"), code)]
        if len(exact) > 1:
            names = "、".join(str(st.get("测站名称")) for st in exact)
            return None, None, (
                f"测站编号 {code or ref} 同时对应多个测站（{names}），请按测站名称辨认"
            )
        if exact:
            station = exact[0]
            name = str(station.get("测站名称") or "").strip()
            number = str(station.get("测站编号") or "").strip()
            if code and number and not _code_matches(number, code):
                # 名称与编号指向不同测站：以原测站名称为准，不让编号串站。
                pass
            return name, station, ""
        if ref:
            # 尚未登记为测站档案时，沿用既有施测单上的原测站引用。
            return ref, None, ""
        return None, None, "缺少测站或测站编号"

    def canonical_station(self, ref, code=None):
        """把测站名称或原编号归一为 (测站名称, 原编号)，无法唯一辨认时返回 (None, None)。

        名称优先；只给编号且编号被多个测站复用时无法唯一辨认，返回 (None, None)，
        由调用方按原样保留或报必填缺失，绝不按编号猜站。
        """
        ref = str(ref or "").strip()
        code = str(code or "").strip()
        stations = self.rows("station_register")
        exact = []
        if ref:
            exact = [st for st in stations
                     if str(st.get("测站名称") or "").strip() == ref]
            if not exact:
                exact = [st for st in stations
                         if _code_matches(st.get("测站编号"), ref)]
        if not exact and code:
            exact = [st for st in stations if _code_matches(st.get("测站编号"), code)]
        if len(exact) > 1:
            # 编号重复时只按编号无法辨认；若名称已命中唯一测站则已在上方返回。
            return None, None
        if not exact:
            return None, None
        station = exact[0]
        name = str(station.get("测站名称") or "").strip()
        number = str(station.get("测站编号") or "").strip()
        return name, number

    def switch_station(self, module: str, station: str | None = None,
                       code: str | None = None) -> dict:
        """把某测站切换到逐记录表示；切换前做一次切换核对。"""
        if module not in DUAL_MODULES:
            return {"ok": False, "message": f"{module} 没有逐记录存储入口", "conflicts": []}
        key, _, error = self.resolve_station(module, station, code)
        if not key or error:
            code_value = code or station or ""
            return {
                "ok": False,
                "message": error or (
                    f"测站编号 {code_value} 无法唯一辨认，请同时给出测站名称"
                    if code_value else "缺少测站或测站编号"
                ),
                "conflicts": [],
            }
        if not self._in_first_batch(module, key):
            return {
                "ok": False,
                "message": f"第一批仅切换南桥、东桥两站的流量记录，{key} 暂不切换",
                "conflicts": [],
            }
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            policy = self._policy(db, module, key)
            conflicts = self._station_conflicts(db, module, key)
            if conflicts:
                return {
                    "ok": False,
                    "message": (
                        f"切换核对发现 {len(conflicts)} 处冲突，{key} 需要先回退旧表示："
                        + "；".join(
                            f"编号 {item['id']} {item['reason']}"
                            for item in conflicts[:5]
                        )
                    ),
                    "module": module,
                    "station": key,
                    "representation": policy,
                    "conflicts": conflicts,
                }
            rows = self._station_rows(db, module, key)
            for row in rows:
                db.execute(
                    "INSERT INTO module_records "
                    "(module, station_key, id, representation, data) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(module, station_key, id) DO UPDATE SET "
                    "representation=excluded.representation, data=excluded.data",
                    (
                        module, station_key(module, row), int(row["id"]), RECORD,
                        json.dumps(row, ensure_ascii=False),
                    ),
                )
            self._set_policy(db, module, key, RECORD)
            return {
                "ok": True,
                "message": (
                    f"{key} 已切换为逐记录表示（{len(rows)} 条记录）"
                    if policy != RECORD else f"{key} 已在逐记录表示（{len(rows)} 条记录）"
                ),
                "module": module,
                "station": key,
                "representation": RECORD,
                "conflicts": [],
            }

    def rollback_station(self, module: str, station: str | None = None,
                         code: str | None = None) -> dict:
        """单独把某测站的流量/测站办理退回旧表示；可重复执行。"""
        if module not in DUAL_MODULES:
            return {"ok": False, "message": f"{module} 没有旧表示回退入口", "conflicts": []}
        key, _, error = self.resolve_station(module, station, code)
        if not key or error:
            code_value = code or station or ""
            return {
                "ok": False,
                "message": error or (
                    f"测站编号 {code_value} 无法唯一辨认，请同时给出测站名称"
                    if code_value else "缺少测站或测站编号"
                ),
                "conflicts": [],
            }
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            policy = self._policy(db, module, key)
            rows = self._station_rows(db, module, key)
            blob_rows = self._read_blob(db, module)
            blob_by_key = {self._row_key(module, row): row for row in blob_rows}
            blob_order = [self._row_key(module, row) for row in blob_rows]
            for row in rows:
                row_key = self._row_key(module, row)
                blob_by_key[row_key] = row
                if row_key not in blob_order:
                    blob_order.append(row_key)
                db.execute(
                    "INSERT INTO module_records "
                    "(module, station_key, id, representation, data) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(module, station_key, id) DO UPDATE SET "
                    "representation=excluded.representation, data=excluded.data",
                    (
                        module, row_key[0], row_key[1], LEGACY,
                        json.dumps(row, ensure_ascii=False),
                    ),
                )
            ordered = [blob_by_key[row_key] for row_key in blob_order if row_key in blob_by_key]
            db.execute(
                "UPDATE modules SET records=? WHERE name=?",
                (json.dumps(ordered, ensure_ascii=False), module),
            )
            before = self._policy(db, module, key)
            self._set_policy(db, module, key, LEGACY)
            message = (
                f"{key} 已退回旧表示（{len(rows)} 条记录仍可查，逐记录副本保留）"
                if before != LEGACY
                else f"{key} 已在旧表示（{len(rows)} 条记录仍可查，可重复回退）"
            )
            return {
                "ok": True,
                "message": message,
                "module": module,
                "station": key,
                "representation": LEGACY,
                "rows": len(rows),
                "conflicts": [],
            }

    def verify_station(self, module: str, station: str | None = None,
                       code: str | None = None) -> dict:
        """只做切换核对，不改变存储表示。"""
        key, _, error = self.resolve_station(module, station, code)
        if not key or error:
            code_value = code or station or ""
            return {
                "ok": False,
                "message": error or (
                    f"测站编号 {code_value} 无法唯一辨认，请同时给出测站名称"
                    if code_value else "缺少测站或测站编号"
                ),
                "conflicts": [],
            }
        with closing(self.connect()) as db:
            conflicts = self._station_conflicts(db, module, key)
            policy = self._policy(db, module, key)
        if conflicts:
            return {
                "ok": False,
                "message": f"切换核对发现 {len(conflicts)} 处冲突，{key} 需要回退旧表示",
                "module": module,
                "station": key,
                "representation": policy,
                "conflicts": conflicts,
            }
        return {
            "ok": True,
            "message": f"切换核对通过，{key} 新旧表示一致",
            "module": module,
            "station": key,
            "representation": policy,
            "conflicts": [],
        }

    @staticmethod
    def _set_policy(db, module, key, representation):
        import datetime

        db.execute(
            "INSERT INTO module_stations (module, station_key, representation, updated_at) "
            "VALUES (?,?,?,?) ON CONFLICT(module, station_key) DO UPDATE SET "
            "representation=excluded.representation, updated_at=excluded.updated_at",
            (
                module,
                key,
                representation,
                datetime.datetime.now(datetime.timezone.utc).isoformat(),
            ),
        )

    def station_summaries(self, module: str) -> dict:
        """按归站引用汇总某模块各测站的记录、状态与当前表示。"""
        with closing(self.connect()) as db:
            merged = self._merge(db, module)
            stations: dict[str, dict] = {}
            status_by_id: dict[tuple[str, int], str] = {}
            for row in merged:
                key = station_key(module, row)
                rid = int(row["id"])
                status_by_id[(key, rid)] = str(row.get("status") or "")
                bucket = stations.setdefault(key, {
                    "station": key,
                    "ids": [],
                    "statuses": {},
                    "representation": (
                        self._policy(db, module, key)
                        if module in DUAL_MODULES else LEGACY
                    ),
                })
                bucket["ids"].append(rid)
                status = status_by_id[(key, rid)]
                bucket["statuses"][status] = bucket["statuses"].get(status, 0) + 1
            for bucket in stations.values():
                bucket["ids"].sort()
                bucket["count"] = len(bucket["ids"])
                bucket["verified"] = sorted(
                    rid for rid in bucket["ids"]
                    if status_by_id[(bucket["station"], rid)] == "已校核"
                )
                if module == "station_register":
                    bucket["flow"] = self.station_report("flow_rate", bucket["station"])
        return {
            "module": module,
            "stations": sorted(stations.values(), key=lambda item: item["station"]),
        }

    def storage_status(self, module: str | None = None) -> dict:
        """汇总逐记录升级状态；供页面与运维接口读取。"""
        with closing(self.connect()) as db:
            policies = [
                {"module": mod, "station": key, "representation": rep}
                for mod, key, rep in db.execute(
                    "SELECT module, station_key, representation FROM module_stations "
                    "ORDER BY module, station_key"
                )
            ]
            modules = []
            for mod in sorted(DUAL_MODULES):
                record_count = db.execute(
                    "SELECT COUNT(*) FROM module_records WHERE module=?", (mod,)
                ).fetchone()[0]
                modules.append({
                    "module": mod,
                    "default": default_representation(mod),
                    "first_batch": (
                        list(settings.flow_upgrade_first_batch)
                        if mod == "flow_rate" else []
                    ),
                    "record_rows": record_count,
                })
        return {
            "ok": True,
            "modules": modules,
            "policies": [p for p in policies if not module or p["module"] == module],
        }

    def decorate_storage(self, module: str, row: dict) -> dict:
        """在列表/详情出口补上存储表示与归站引用（不写回存储）。"""
        if module not in DUAL_MODULES:
            return row
        key = station_key(module, row)
        decorated = dict(
            row,
            存储表示=self.representation(module, key),
            归站引用=key,
        )
        if module == "flow_rate":
            siblings = sorted(
                (r for r in self.rows(module) if station_key(module, r) == key),
                key=lambda item: (_flow_serial(item) is None,
                                  _flow_serial(item) or 0,
                                  int(item.get("id", 0))),
            )
            if _flow_serial(row) is None:
                # 旧施测单没有站内编号时，按同站记录顺序给出只读的施测单号。
                for position, sibling in enumerate(siblings, start=1):
                    if int(sibling.get("id", -1)) == int(row.get("id", -1)):
                        decorated["施测单号"] = position
                        break
        return decorated


class _Transaction:
    __slots__ = ("db", "module", "merged", "blob_rows", "record_rows", "snapshot")

    def __init__(self, *, db, module, merged, blob_rows, record_rows, snapshot):
        self.db = db
        self.module = module
        self.merged = merged
        self.blob_rows = blob_rows
        self.record_rows = record_rows
        self.snapshot = snapshot


store = Store()
