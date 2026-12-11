# Arale（智能电表测试台）

面向智能电表的黑盒通信采集（主力）与白盒 SWD/GDB 联调工程，覆盖 DL/T645-07、DL/T698.45、BLE 蓝牙以及 Cortex-M SWD/GDB 硬件调试链路，支持在 `project/` 下按型号并行管理多款电表测试方案。

> **开发与测试约定**：详见 [GEMINI.md](GEMINI.md) 与 [CLAUDE.md](CLAUDE.md)（只跑真机实测，禁止新建离线虚拟测试、冒烟与自动检查脚本）。

---

## 一、四层架构与依赖方向

```text
第 4 层：项目与日常测试方案层（project/<型号>/）
         ├── tests_com/   纯串口 / BLE 黑盒测试方案（主力入口）
         ├── tests/       白盒 / 混测测试方案（按需使用）
         └── whitebox/    绑定该型号固件源码的白盒专用逻辑
                            │
                            ▼
第 3 层：通用业务层（application/，跨表可复用，不依赖 project）
         ├── 领域原子能力：meter / energy / freezes / events / plc / rs485 / modules / bluetooth
         ├── 通用编排流：  services/（跨时、全量冻结、状态快照恢复、清零、费率、蓝牙全流）
         └── 通用调试封装：debug/（统一 GDB/SWD/compose/bench/environment）与 execution.py
                            │
                            ▼
第 2 层：协议与调试引擎层（src/meterlib/ + src/swdbg/）
         ├── src/meterlib/  645 / 698 / BLE / session / transport 通信协议引擎
         └── src/swdbg/     J-Link / CMSIS-DAP / GDB / ELF / ctext / probe_guard / gdbvalue 调试引擎
                            │
                            ▼
第 1 层：中立基础层（src/common/）
         runlog / judge / config（profile & machspec） / cli / jsonc / snapdiff / winpnp
```

依赖规则：
- `src/common` 不依赖协议、调试与任何工程配置。
- `src/meterlib` 与 `src/swdbg` 各自独立，不依赖 `application` 或 `project`。
- `application` 只放跨表可复用的通用业务与调试封装，不依赖 `project`。
- `project/<型号>/` 存放具体电表的配置档案、黑盒/白盒测试方案及绑定该型号固件的白盒逻辑。

---

## 二、目录结构

```text
Arale/
├── start.bat                              双击启动 GUI 桌面控制台（主力入口，传 --tui 可切备用 TUI）
├── start_tui.bat                          双击启动全屏 TUI 备用控制台（Rich 备用屏）
├── start.py                               TUI 备用控制台入口（复用 ui/core.py）
├── ui/                                    控制台共用核与 GUI 前端
│   ├── blueprints.py                      26 项黑盒实验步骤蓝图与预留格式化数据表引擎
│   ├── core.py                            工作区扫描、电表连接/热插拔监测、单串口任务调度与遥测解析
│   ├── meter_sim.py                       抽象电表演示仿真引擎（单芯/双芯切换、环境注入与真实 698/645 逐字节解剖）
│   ├── gui_server.py                      纯标准库本地 HTTP + SSE 服务（自动弹出独立桌面窗口）
│   └── index.html                         浅色清爽实验室风前端（步骤蓝图、实时填表、电表演示台与深浅切换）
├── README.md                              本文件：架构与入口总览
├── GEMINI.md                              Gemini / Antigravity 工程规则与自动推送规范
├── CLAUDE.md                              Claude 工程规则与自动推送规范
├── pyproject.toml                         Python 依赖与包映射声明
├── .gitignore                             忽略缓存、运行日志与本地调试转储
├── .vscode/
│   └── launch.json                        VS Code 调试配置
│
├── src/                                   底层引擎
│   ├── common/                            中立基础模块（runlog / judge / config / cli / jsonc / snapdiff / winpnp）
│   ├── meterlib/                          通信协议与传输引擎（frame / transport / ble / p645 / p698 / session）
│   └── swdbg/                             SWD / GDB 调试引擎（probesel / probe* / breakpoint / gdbinit / elf / resolve / csrc / ctext / gdbvalue / probe_guard / jlink / restore / selfcheck）
│
├── application/                           通用应用层（跨表可复用）
│   ├── __init__.py                        应用层出口
│   ├── meter/__init__.py                  Meter 会话封装，以及表钟、费率、清零、拉合闸操作
│   ├── objects.py                         业务 OI/OAD/OMD、事件列与倍率规则
│   ├── operations.py                      通用读写、记录查询与换算（返回 Operation / Collection）
│   ├── result.py                          结果序列化、自动日志与异常记录
│   ├── execution.py                       白盒测试运行器（串口/GDB 生命周期、Judge、收尾、退出码）
│   ├── energy.py                          电量读取与双芯比对
│   ├── freezes.py                         冻结配置、瞬时触发与记录读取
│   ├── events.py                          事件配置、计数、记录读取与清零
│   ├── bluetooth.py                       蓝牙参数与业务操作
│   ├── plc.py                             载波端口配置与波特率协商
│   ├── rs485.py                           RS485 端口读写
│   ├── modules.py                         模组列表、版本与对象权限读取
│   ├── services/                          纯电表跨领域编排（clocks / freezes / events / rates / clearing / parameters / bluetooth / discovery / state / common）
│   └── debug/                             通用白盒调试封装与配置加载器（gdb / swd / compose / observations / bench / config / environment）
│
├── project/                               多型号表项目与日常测试方案
│   ├── __init__.py                        多型号入口（默认激活 ez315，支持 project.use("<型号>") 与 ARALE_MODEL 切换）
│   ├── debug_host.json                    本机白盒调试工具路径与探针配置（可用 MENGXI_DEBUG_CONFIG 覆盖）
│   └── ez315/                             EZ315 型号项目
│       ├── __init__.py                    加载 ez315_fm33a0610.meta.json
│       ├── ez315_fm33a0610.meta.json      表号、双芯地址、RAM 变量表与固件路径
│       ├── ez315_fm33a0610.frames.json    已验证帧配置叠加层
│       ├── tests_com/                     主力：纯串口/BLE 黑盒采集方案（26 个脚本：25 个 _test_*.py + 1 个持续抄表工具）
│       ├── tests/                         白盒/混测方案（36 个 _test_*.py + _suite.py 套件入口）
│       └── whitebox/                      绑定 EZ315 固件的白盒专用逻辑（原 application/services_debug）
│
├── scripts/                               实机运维脚本
│   ├── check_com_swd.py                   串口与 SWD 实机台面体检
│   ├── _check_aa80_vs_swd.py              实机 AA80（串口）与 SWD 逐字节等价对照
│   ├── _restore_all.py                    实机总复位（放行调试核、恢复真实表钟与合闸、退厂内）
│   └── _install_gdb.py                    从 MSYS2 拉取带 Python 支持的 gdb-multiarch
│
└── 资料/                                  接口手册、功能规范、测试思路与实测记录
```

---

## 三、核心原理与两条链路

### 1. 串口 / BLE 黑盒链路（主力）
- 串口默认参数由 `meterlib.transport` 统一提供：`9600bps`、`8E1`。
- `Meter()` 默认自动枚举串口并读钟探活（仅唯一应答口时选用）；也可显式传入 `port`、线路参数或 USB 匹配条件 `match={"vid": ..., "pid": ...}`。
- 业务操作统一通过 `application.operations` 与领域模块执行，返回 `Operation` / `Collection`，完整保留请求 APDU、TX/RX 原帧、应答值、DAR、诊断信息与异常；黑盒采集库只记录客观证据，不生成通过/失败结论。
- 完整串口业务库 API 见 [资料/串口业务库接口.md](资料/串口业务库接口.md)。

### 2. SWD / GDB 白盒链路（按需参考）
- 利用固件 `.out` 的 ELF 符号与 DWARF 行号信息定址，由 `swdbg.probesel` 自动识别探针端（J-Link 走 `pylink-square` / `JLinkGDBServerCL`；CMSIS-DAP 走 `pyocd` / `pyocd gdbserver`），向上暴露同一套 Python 接口。
- 型号专用的白盒判据与断点定义隔离在 `project/<型号>/whitebox/`，避免污染通用 `application/` 层。

---

## 四、常用代码入口

| 函数 / 类 | 所在模块 | 用途 |
| --- | --- | --- |
| `runlog.execute()` / `runlog.emit()` | `src/common/runlog.py` | 配置 A/B 通道输出与日志 JSON/JSONL，记录运行过程 |
| `Meter` / `read_clock()` / `set_clock()` | `application/meter/__init__.py` | 串口/698 会话管理，以及表钟、费率、清零、拉合闸 |
| `read_values()` / `read_records()` / `read_record_values()` | `application/operations.py` | 通用批量读值、记录读取与倍率换算 |
| `read_config()` / `write_config()` / `trigger_instant()` / `read_record()` | `application/freezes.py` | 冻结配置、瞬时冻结触发与记录读取 |
| `read_freeze_all_data()` | `application/services/freezes.py` | 按实际配置分批锁定读取全部冻结对象数据 |
| `cross_time()` | `application/services/clocks.py` | 拨钟并等待跨时间边界，采集前后表钟与数据 |
| `snapshot_state()` / `restore_state()` | `application/services/state.py` | 保存并恢复表钟、参数与冻结配置原值 |
| `read_event_config()` / `write_event_config()` / `read_event_records()` | `application/events.py` | 事件配置读写与记录采集 |
| `project.use("<型号>")` | `project/__init__.py` | 切换当前活动表型号配置（默认 `ez315`） |

### 串口 698 最小示例

```python
import project  # 加载默认型号（ez315）配置；多型号可用 project.use("ez315")
from application.meter import Meter
from application import objects, operations, freezes
from meterlib import p698

with Meter() as meter:
    oad = p698.compose_oad(objects.OI_ENERGY_FORWARD, objects.ATTR_ENERGY_4, 1)
    values = operations.read_values(meter, [oad])
    rows = freezes.read_record(meter, 2, (oad,), pos=1)
```

---

## 五、环境安装与实机常用命令

### 1. 安装（Python >= 3.11）

```powershell
pip install -e .
# 按需加装可选硬件后端：
pip install -e ".[jlink,cmsis-dap,bluetooth]"
```

### 2. 实机运行命令

```powershell
# 推荐（主力）：启动 GUI 桌面控制台（浅色实验室风 + 深浅切换，内置原始输出与可选“另开黑窗”，实时流程图/数据/帧流/历史日志）
.\start.bat
python ui/gui_server.py
python ui/gui_server.py --browser   # 在默认浏览器标签页打开

# 备用：启动全屏 TUI 控制台（Enter/a 另开旁置黑窗，右侧实时流程与数据看板）
.\start_tui.bat
.\start.bat --tui
python start.py
python start.py --no-log            # 启动时默认关闭日志落盘（可在界面按 l 随时切回）
python start.py --once              # 单次打印引擎、业务层与方案总览

# 主力：纯串口 / BLE 黑盒采集（以 ez315 为例）
python project/ez315/tests_com/_test_1_1_energy.py
python project/ez315/tests_com/_test_7_2_plc.py --help

# 实机运维工具
python -m application.debug.environment
python scripts/check_com_swd.py
python scripts/_check_aa80_vs_swd.py
python scripts/_restore_all.py

# 白盒测试入口（按需使用）
python project/ez315/tests/_suite.py
python project/ez315/tests/_test_4_6_aa80.py
python -m project.ez315.whitebox.catalog
```
