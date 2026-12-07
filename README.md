# 帧收发基础（蒙西表计测试台）

面向智能电表的黑盒通信采集与白盒 SWD/GDB 联调工程，覆盖 DL/T645-07、DL/T698.45、BLE 蓝牙以及 Cortex-M SWD/GDB 硬件调试链路。

> **开发与测试约定**：详见 [GEMINI.md](GEMINI.md) 与 [CLAUDE.md](CLAUDE.md)（只跑真机实测，禁止新建离线虚拟测试、冒烟与自动检查脚本）。

---

## 一、四层架构与依赖方向

```text
project/tests/ (白盒/混测脚本)          project/tests_com/ (纯串口/BLE 黑盒脚本)
        │                                          │
        ▼                                          ▼
application/services_debug/                application/services/
application/debug/ & execution.py          application/ (meter, energy, freezes, events, plc, rs485, modules, bluetooth)
        │                                          │
        └──────────────────┬───────────────────────┘
                           ▼
             application/operations.py / objects.py / result.py
                           │
            ┌──────────────┴──────────────┐
            ▼                             ▼
      src/swdbg/                    src/meterlib/
  (J-Link / CMSIS-DAP / GDB)   (p645 / p698 / session / transport / ble)
            │                             │
            └──────────────┬──────────────┘
                           ▼
                      src/common/
            (runlog / judge / cardslot / profile / machspec)
```

依赖规则：
- `src/common` 为中立层，不依赖协议、调试与工程配置。
- `src/meterlib` 与 `src/swdbg` 各自独立，不依赖 `application` 或 `project`。
- `application` 统一组织黑盒领域操作、跨领域编排、白盒调试与运行器，不依赖 `project`。
- `project` 仅保存单表环境配置与独立测试入口脚本。

---

## 二、目录结构

```text
帧收发基础/
├── README.md                          本文件：架构与入口总览
├── GEMINI.md                          Gemini / Antigravity 工程规则与自动推送规范
├── CLAUDE.md                          Claude 工程规则与自动推送规范
├── pyproject.toml                     Python 依赖与包映射声明
├── .gitignore                         忽略缓存、运行日志与本地调试转储
├── .vscode/
│   └── launch.json                    VS Code 调试配置
│
├── src/                               底层引擎
│   ├── common/                        中立基础模块
│   │   ├── __init__.py                惰性导出入口
│   │   ├── cardslot.py                活动配置槽（profile / machspec 底座）
│   │   ├── profile.py                 当前表画像取用入口
│   │   ├── machspec.py                当前本机调试配置取用入口
│   │   ├── cli.py                     命令行参数守卫 guard_argv
│   │   ├── runlog.py                  统一日志（A/B 通道、文本与 JSON/JSONL、故障台账）
│   │   ├── judge.py                   白盒判据三态结论（PASS / FAIL / TBD）与退出码
│   │   ├── jsonc.py                   带注释 JSON 读取
│   │   ├── ctext.py                   C 源码文本解析原语
│   │   ├── gdbvalue.py                GDB 变量值解析
│   │   ├── hashfile.py                文件 SHA-256 指纹
│   │   ├── probe_guard.py             物理探针跨进程独占文件锁
│   │   ├── snapdiff.py                字节快照逐块求差
│   │   └── winpnp.py                  Windows 设备树查询与重启
│   ├── meterlib/                      通信协议与传输层
│   │   ├── __init__.py                包出口
│   │   ├── frame.py                   报文类型 Frame 与协议常量
│   │   ├── transport.py               串口选口、线路参数配置与原始字节收发
│   │   ├── ble.py                     Bleak BLE 扫描、GATT 分包、通知与 WinRT 配对
│   │   ├── p645.py                    DL/T645-07 组帧/解码与 AA80 直读
│   │   ├── p698.py                    DL/T698.45 组帧/AXDR/APDU/COMDCB/安全适配
│   │   └── session.py                 698 事务匹配、分帧、分页与安全会话
│   └── swdbg/                         SWD / GDB 调试引擎
│       ├── __init__.py                包出口
│       ├── probesel.py                探针自动识别（J-Link / CMSIS-DAP）
│       ├── probe.py                   SWD 后台无停核读写门面
│       ├── probe_jlink.py             J-Link 后端（pylink-square）
│       ├── probe_cmsis.py             CMSIS-DAP 后端（pyOCD）
│       ├── breakpoint.py              GDB/FPB 硬件断点、停核读局部量与注入
│       ├── gdbinit.py                 .out 函数范围、指令流与调用点索引
│       ├── elf.py                     .out ELF 符号与地址解析
│       ├── resolve.py                 变量名到地址的统一解析器
│       ├── csrc.py                    C 源码函数范围与行号索引
│       ├── jlink.py                   J-Link 枚举、体检与恢复
│       ├── restore.py                 释放被调试器停住的内核与 FPB 断点槽
│       └── selfcheck.py               探针 / 断点 / 观察点实机三关联通检查
│
├── application/                       统一应用层
│   ├── __init__.py                    应用层出口
│   ├── meter/__init__.py              Meter 会话封装，以及表钟、费率、清零、拉合闸操作
│   ├── objects.py                     业务 OI/OAD/OMD、事件列与倍率规则
│   ├── operations.py                  通用读写、记录查询与换算（返回 Operation / Collection）
│   ├── result.py                      结果序列化、自动日志与异常记录
│   ├── execution.py                   白盒测试运行器（串口/GDB 生命周期、Judge、收尾、退出码）
│   ├── energy.py                      电量读取与双芯比对
│   ├── freezes.py                     冻结配置、瞬时触发与记录读取
│   ├── events.py                      事件配置、计数、记录读取与清零
│   ├── bluetooth.py                   蓝牙参数与业务操作
│   ├── plc.py                         载波端口配置与波特率协商
│   ├── rs485.py                       RS485 端口读写
│   ├── modules.py                     模组列表、版本与对象权限读取
│   ├── services/                      纯电表跨领域编排服务
│   │   ├── clocks.py                  拨钟与跨时间边界采集（cross_time）
│   │   ├── freezes.py                 全量冻结配置读取与分批锁记录采集
│   │   ├── events.py                  事件采集编排
│   │   ├── rates.py                   费率/时段编排
│   │   ├── clearing.py                清零编排
│   │   ├── parameters.py              645/698 参数读写编排
│   │   ├── bluetooth.py               蓝牙完整采集流程
│   │   ├── state.py                   表钟/参数/冻结状态快照与恢复（snapshot_state / restore_state）
│   │   └── common.py                  服务层公共辅助
│   ├── debug/                         白盒调试统一封装与本机配置
│   │   ├── config.py                  本机白盒调试工具路径与探针配置
│   │   ├── config.meta.json           本机配置期望清单
│   │   ├── environment.py             本机白盒工具与依赖环境核对（python -m application.debug.environment）
│   │   ├── bench.py                   串口与 SWD 实机台面体检库
│   │   ├── gdb.py                     统一 GDB 会话接口
│   │   ├── swd.py                     统一 SWD 探针接口
│   │   └── observations.py            白盒变量观测辅助
│   └── services_debug/                白盒/混测组合业务（39 个子项业务模块、catalog.py、watch.py 等）
│
├── project/                           单表工程配置与测试脚本
│   ├── __init__.py                    从 ez315_fm33a0610.meta.json 加载 CURRENT
│   ├── ez315_fm33a0610.meta.json      表号、双芯地址、RAM 变量表与固件路径
│   ├── ez315_fm33a0610.frames.json    已验证帧配置叠加层
│   ├── tests/                         白盒/混测脚本（36 个 _test_*.py + _suite.py 套件入口）
│   └── tests_com/                     纯串口/BLE 黑盒采集脚本（23 个 _test_*.py 及配套说明）
│
├── scripts/                           实机运维脚本
│   ├── check_com_swd.py               串口与 SWD 实机台面体检
│   ├── _check_aa80_vs_swd.py          实机 AA80（串口）与 SWD 逐字节等价对照
│   ├── _restore_all.py                实机总复位（放行调试核、恢复真实表钟与合闸、退厂内）
│   └── _install_gdb.py                从 MSYS2 拉取带 Python 支持的 gdb-multiarch
│
└── 资料/                              接口手册、功能规范、测试思路与实测记录
```

---

## 三、核心原理与两条链路

### 1. 串口 / BLE 黑盒链路
- 串口默认参数由 `meterlib.transport` 统一提供：`9600bps`、`8E1`。
- `Meter()` 默认自动枚举串口并读钟探活（仅唯一应答口时选用）；也可显式传入 `port`、线路参数或 USB 匹配条件 `match={"vid": ..., "pid": ...}`。
- 业务操作统一通过 `application.operations` 与领域模块执行，返回 `Operation` / `Collection`，完整保留请求 APDU、TX/RX 原帧、应答值、DAR、诊断信息与异常；黑盒采集库只记录客观证据，不生成通过/失败结论。
- 完整串口业务库 API 见 [资料/串口业务库接口.md](资料/串口业务库接口.md)。

### 2. SWD / GDB 白盒链路
- 利用固件 `.out` 的 ELF 符号与 DWARF 行号信息定址，由 `swdbg.probesel` 自动识别探针端（J-Link 走 `pylink-square` / `JLinkGDBServerCL`；CMSIS-DAP 走 `pyocd` / `pyocd gdbserver`），向上暴露同一套 Python 接口。
- **不停核观测**：走 `swdbg.probe` 发起 SWD AHB-AP 后台读取，或经串口 AA80（`application.services_debug.watch`）直读管理芯 RAM。
- **停核断点与局部量观测**：走 `swdbg.breakpoint` 经 GDB Remote Serial Protocol 配置 Cortex-M 硬件 FPB 断点与 DWT 观察点。
- 白盒脚本统一调用 `application.execution.run_subitem` 管理生命周期：`打开串口 → 按需打开 GDB/SWD → 执行步骤 → 关闭调试会话 → 收尾恢复 → 关闭串口 → 输出 Judge 结论/日志/退出码`。

---

## 四、常用代码入口

### 常用函数速查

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
| `execution.run_subitem()` | `application/execution.py` | 白盒测试子项统一运行外壳 |

### 串口 698 最小示例

```python
import project  # 加载表地址与工程配置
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

### 2. 实机运维与测试命令

```powershell
# 本机白盒工具路径与依赖核对
python -m application.debug.environment

# 实机串口与 SWD 台面体检（加 --full 增加 GDB 断点/观察点实机三关）
python scripts/check_com_swd.py
python scripts/check_com_swd.py --full

# 实机 AA80 与 SWD 逐字节对照
python scripts/_check_aa80_vs_swd.py

# 测试结束后总复位（放行调试核、恢复真实时间与合闸、退出厂内）
python scripts/_restore_all.py

# 帧目录查询
python -m application.services_debug.catalog

# 运行白盒测试套件 / 单个白盒脚本
python project/tests/_suite.py
python project/tests/_test_4_6_aa80.py

# 运行纯串口黑盒采集脚本示例
python project/tests_com/_test_1_1_energy.py
python project/tests_com/_test_7_2_plc.py --help
```
