# 水文水资源监测系统

水文工程师、测站值守员和数据分析师共同管理水文测站的流量水位监测，记录水质采样数据和洪水预警，核验报汛数据后编制水资源公报。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   ├── app/routers/storage.py   逐记录存储切换/核对/回退运维接口
│   └── app/store.py          SQLite 数据仓库（新旧两种表示并存）
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 测站登记 | `station_register` | 测站档案 | 测站编号、测站名称、所在流域 |
| 水位监测 | `water_level` | 水位数据 | 关联测站、水位值、警戒水位 |
| 流量监测 | `flow_rate` | 流量数据 | 关联测站、流量值、流速 |
| 雨量监测 | `rainfall_monitor` | 雨量数据 | 关联测站、时段雨量、日雨量 |
| 水质监测 | `water_quality` | 水质数据 | 采样断面、采样深度、水温 |
| 泥沙测验 | `sediment_test` | 泥沙数据 | 关联测站、含沙量、输沙率 |
| 洪水预警 | `flood_warning` | 预警信息 | 预警编号、影响流域、预警等级 |
| 报汛电报 | `report_telegram` | 报汛档案 | 发报测站、发报时间、水情要素 |
| 仪器校准 | `instrument_calib` | 校准记录 | 仪器名称、仪器编号、校准参数 |
| 地下水监测 | `groundwater_level` | 地下水位 | 监测井号、井位坐标、地下水埋深 |
| 水资源公报 | `water_resource` | 公报档案 | 公报年份、公报范围、水资源量 |
| 水库运行 | `reservoir_oper` | 调度档案 | 水库名称、库水位、库容 |
| 流域调查 | `basin_survey` | 调查报告 | 调查流域、调查内容、地貌特征 |
| 应急演练 | `emergency_drill` | 演练记录 | 演练方案、参与单位、演练科目 |
| 资料整编 | `hydrology_archive` | 整编档案 | 整编年度、整编项目、原始数据 |
| 污染事件 | `pollution_event` | 事件档案 | 事件编号、发生河段、污染物 |
| 经费预算 | `expend_budget` | 预算台账 | 预算项目、预算年度、预算金额 |
| 公众服务 | `public_service` | 服务记录 | 服务内容、服务对象、服务方式 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 逐记录存储升级

`store.py` 保留旧的整模块 JSON 表示（`modules.records`，兼容既有施测单和测站编号）
与逐条写入的 `module_records` 表。每个测站当前的存储表示记录在 `module_stations`：

- `测站登记`（`station_register`）默认升级为逐记录；测站编号保持原值。
- `流量监测`（`flow_rate`）默认仍用旧表示，上线第一批只切换**南桥、东桥**两站的流量记录。
- 归站引用按原测站辨认：名称优先，其次原测站编号；编号相同不会把记录归到另一站。
  编号被多个测站复用时，只写编号无法新增施测单，必须同时给出测站名称。
- 核对只比较同一测站的同一笔记录；切换后新增的记录属于正常增量，不算冲突。
- 回退只影响指定测站，其他测站继续使用升级结构；回退会把逐记录副本同步回旧表示，
  已确认和已登记记录仍可查，可重复执行。合并读取按「归站引用 + 编号」去重，
  水情链路不会同时采用新旧两份读数。

运维接口：

```bash
# 查看升级状态
curl http://127.0.0.1:8000/api/storage/status

# 切换核对 / 切换 / 单独回退（module 可省略，默认 flow_rate）
curl -X POST http://127.0.0.1:8000/api/storage/verify   -H 'Content-Type: application/json' \
     -d '{"module":"flow_rate","station":"南桥"}'
curl -X POST http://127.0.0.1:8000/api/storage/switch   -H 'Content-Type: application/json' \
     -d '{"module":"flow_rate","station":"南桥"}'
curl -X POST http://127.0.0.1:8000/api/storage/rollback -H 'Content-Type: application/json' \
     -d '{"module":"flow_rate","station":"南桥"}'

# 单站归属与核校结果（测站登记会同时返回该站的流量办理）
curl 'http://127.0.0.1:8000/api/storage/station?module=flow_rate&station=南桥'
```

页面侧：流量监测、测站登记工作台顶部有「逐记录存储升级」面板，可按测站名称或
原测站编号切换、核对、回退；列表新增「存储表示」「归站引用」两列，流量行还带
按站序号 `施测单号`。`/api/flow_rate/stations` 和 `/api/station_register/stations`
按同一归站引用汇总各测站的实际归属与校核结果。
