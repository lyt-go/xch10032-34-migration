"""运行配置：端口、跨域、运行环境与逐记录存储切换范围。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    app_name: str = "水文水资源监测系统"
    env: str = "local"
    port: int = 8000
    allowed_origins: list[str] = field(
        default_factory=lambda: [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ]
    )
    page_size_default: int = 20
    page_size_max: int = 200
    # 已经切换到逐条记录存储、但仍保留旧表示回退能力的模块。
    dual_storage_modules: tuple[str, ...] = ("flow_rate", "station_register")
    # 流量监测默认仍走旧表示；逐记录切换按测站推进。
    flow_rate_default_representation: str = "legacy"
    # 测站登记整体升级为逐记录，测站编号保持原值。
    station_register_default_representation: str = "record"
    # 第一批允许切换流量记录的测站，按测站名称中的关键字匹配。
    flow_upgrade_first_batch: tuple[str, ...] = ("南桥", "东桥")
    # 允许通过环境变量覆盖第一批名单（逗号分隔）。
    flow_upgrade_batch_env: str = "WORKBENCH_FLOW_FIRST_BATCH"


settings = Settings()
