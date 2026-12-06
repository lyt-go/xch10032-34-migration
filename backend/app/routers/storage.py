"""存储升级运维接口：按测站切换逐记录表示、切换核对与单独回退。

参数既支持 JSON 请求体，也支持查询参数，方便运维脚本与页面共用。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from app.store import store

router = APIRouter(prefix="/api/storage", tags=["存储升级"])

DUAL_MODULES = ("flow_rate", "station_register")

MODULE_ALIASES = {"module", "module_key", "模块"}
STATION_ALIASES = {"station", "station_name", "name", "测站", "测站名称", "关联测站"}
CODE_ALIASES = {"code", "station_code", "测站编号", "关联测站编号", "原测站编号"}


def _module(value: str | None) -> str:
    value = (value or "flow_rate").strip()
    if value not in DUAL_MODULES:
        raise HTTPException(status_code=404, detail=f"{value} 没有逐记录存储升级入口")
    return value


async def _params(request: Request) -> dict[str, Any]:
    params: dict[str, Any] = dict(request.query_params)
    try:
        body = await request.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        for key, value in body.items():
            if value is not None and str(value).strip():
                params[key] = value
    return params


def _pick(params: dict[str, Any], aliases: set[str]) -> str | None:
    for alias in aliases:
        value = params.get(alias)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


async def _read(request: Request) -> tuple[str, str | None, str | None]:
    params = await _params(request)
    return (
        _module(_pick(params, MODULE_ALIASES)),
        _pick(params, STATION_ALIASES),
        _pick(params, CODE_ALIASES),
    )


def _run(func, module: str, station: str | None, code: str | None) -> dict[str, Any]:
    result = func(module, station, code)
    if module == "station_register" and result.get("station"):
        result["flow"] = store.station_report("flow_rate", result["station"])
    return result


@router.get("/status")
def storage_status(module: str | None = Query(default=None)) -> dict[str, Any]:
    """逐记录升级状态：默认表示、第一批名单和逐站切换结果。"""
    return store.storage_status(_module(module) if module else None)


@router.get("/station")
def storage_station(
    module: str = Query(default="flow_rate"),
    station: str | None = Query(default=None),
    code: str | None = Query(default=None),
) -> dict[str, Any]:
    """单站切换核对明细：实际归属、编号和核校结果。"""
    module = _module(module)
    ref = station or code
    if not ref:
        raise HTTPException(status_code=400, detail="缺少测站或测站编号")
    report = store.station_report(module, ref)
    if not report["station"]:
        raise HTTPException(status_code=400, detail="缺少测站或测站编号")
    if module == "station_register":
        # 同一归站引用继续查该站升级后的流量办理。
        report["flow"] = store.station_report("flow_rate", report["station"])
    return report


@router.get("/{module_key}/station")
def storage_station_by_module(
    module_key: str,
    station: str | None = Query(default=None),
    code: str | None = Query(default=None),
) -> dict[str, Any]:
    module = _module(module_key)
    ref = station or code
    if not ref:
        raise HTTPException(status_code=400, detail="缺少测站或测站编号")
    report = store.station_report(module, ref)
    if module == "station_register":
        report["flow"] = store.station_report("flow_rate", report["station"])
    return report


@router.post("/verify")
async def storage_verify(request: Request) -> dict[str, Any]:
    """切换核对：只比较新旧表示，不改动存储。"""
    module, station, code = await _read(request)
    return _run(store.verify_station, module, station, code)


@router.post("/switch")
async def storage_switch(request: Request) -> dict[str, Any]:
    """把某测站切换到逐条写入的记录表示。"""
    module, station, code = await _read(request)
    return _run(store.switch_station, module, station, code)


@router.post("/rollback")
async def storage_rollback(request: Request) -> dict[str, Any]:
    """单独把某测站退回旧表示；可重复执行，不影响其他测站。"""
    module, station, code = await _read(request)
    return _run(store.rollback_station, module, station, code)


# 语义别名，方便旧入口/运维脚本按不同叫法触发。
@router.post("/migrate")
async def storage_migrate(request: Request) -> dict[str, Any]:
    module, station, code = await _read(request)
    return _run(store.switch_station, module, station, code)


@router.post("/revert")
async def storage_revert(request: Request) -> dict[str, Any]:
    module, station, code = await _read(request)
    return _run(store.rollback_station, module, station, code)


@router.post("/{module_key}/switch")
async def storage_module_switch(module_key: str, request: Request) -> dict[str, Any]:
    module, station, code = await _read(request)
    return _run(store.switch_station, _module(module_key), station, code)


@router.post("/{module_key}/rollback")
async def storage_module_rollback(module_key: str, request: Request) -> dict[str, Any]:
    module, station, code = await _read(request)
    return _run(store.rollback_station, _module(module_key), station, code)
