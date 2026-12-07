#!/usr/bin/env python3
"""Arale 全屏 TUI 控制台：查看引擎、下属业务层与多型号测试方案并一键启动。"""
import argparse
import ast
from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from rich import box
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore

ROOT = Path(__file__).resolve().parent
SRC_DIR = ROOT / "src"

_PROBE_SCRIPT = r"""
import json, sys, time
from pathlib import Path
root = Path(sys.argv[1])
model_name = sys.argv[2] if len(sys.argv) > 2 else ''
sys.path[:0] = [str(root), str(root / 'src')]
import project
if model_name:
    try:
        project.use(model_name)
    except Exception:
        pass
from meterlib import transport, session
out = {'ok': False, 'port': None, 'clock': None, 'ports': [], 'detail': '', 'errors': []}
try:
    hits = transport.candidates({})
    out['ports'] = [f"{h['device']}({h['desc']})" for h in hits]
    if not hits:
        out['detail'] = '未检测到串口设备，请检查 USB-485 线与驱动'
    else:
        settings = transport._serial_kw()
        passed = []
        for h in hits:
            dev = h['device']
            ser = None
            try:
                ser = transport._open_port(dev, settings, False)
                ok, why = session._probe_clock(ser)
            except Exception as exc:
                ok, why = False, f'{type(exc).__name__}: {exc}'
            finally:
                if ser is not None:
                    try:
                        ser.close()
                    except Exception:
                        pass
                    time.sleep(0.2)
            if ok:
                passed.append((dev, why))
            else:
                out['errors'].append(f'{dev}: {why}')
        if len(passed) == 1:
            dev, why = passed[0]
            out['ok'] = True
            out['port'] = dev
            out['clock'] = why.replace('应答表钟=', '').strip()
            out['detail'] = f'{dev} 已连通 ({why})'
        elif len(passed) > 1:
            out['detail'] = '多个串口同时应答: ' + ', '.join(d for d, _ in passed)
        else:
            out['detail'] = '串口已发现但表未应答: ' + '; '.join(out['errors'][:2])
except Exception as exc:
    out['detail'] = f'{type(exc).__name__}: {exc}'
print(json.dumps(out, ensure_ascii=False))
"""


@dataclass
class ConnStatus:
    state: str = "checking"  # "checking" | "ok" | "fail"
    port: Optional[str] = None
    clock: Optional[str] = None
    ports: List[str] = field(default_factory=list)
    detail: str = "正在检测串口与电表通信..."
    checked_at: str = "-"
    seq: int = 0


def _list_com_devices() -> Tuple[str, ...]:
    try:
        import serial.tools.list_ports
        return tuple(sorted(p.device for p in serial.tools.list_ports.comports()))
    except Exception:
        return ()


def _ensure_pythonpath_env(env: Dict[str, str]) -> Dict[str, str]:
    existing = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    wanted = [str(ROOT), str(SRC_DIR)]
    merged = [p for p in wanted if p not in existing] + existing
    env["PYTHONPATH"] = os.pathsep.join(merged)
    return env


def _probe_connection_once(model_name: str) -> ConnStatus:
    env = _ensure_pythonpath_env(os.environ.copy())
    env["RUNLOG_NO_FILE"] = "1"
    now = datetime.now().strftime("%H:%M:%S")
    try:
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", _PROBE_SCRIPT, str(ROOT), model_name],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        if proc.returncode == 0 and lines:
            data = json.loads(lines[-1])
            return ConnStatus(
                state="ok" if data.get("ok") else "fail",
                port=data.get("port"),
                clock=data.get("clock"),
                ports=list(data.get("ports") or []),
                detail=data.get("detail") or ("通信正常" if data.get("ok") else "连接失败"),
                checked_at=now,
            )
        err = (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip().splitlines()
        msg = err[-1] if err else f"探测失败(exit={proc.returncode})"
        return ConnStatus(state="fail", detail=msg[:120], checked_at=now)
    except Exception as exc:
        return ConnStatus(state="fail", detail=f"{type(exc).__name__}: {exc}", checked_at=now)

ENGINE_META = {
    "meterlib": ("通信协议引擎", "DL/T645-07、DL/T698.45、BLE 与串口传输会话"),
    "swdbg": ("SWD/GDB 调试引擎", "J-Link / CMSIS-DAP 探针读写、硬件断点与 ELF 解析"),
    "common": ("中立基础层", "统一日志 runlog、判据 judge、配置槽与通用工具"),
}

APP_GROUP_ORDER = ("领域能力", "编排服务", "调试封装")
ENGINE_ORDER = ("meterlib", "swdbg", "common")


@dataclass
class ModuleInfo:
    name: str
    path: Path
    rel_path: str
    category: str
    group: str
    summary: str
    lines: int
    exports: List[str] = field(default_factory=list)
    imports: Set[str] = field(default_factory=set)
    engines: List[str] = field(default_factory=list)
    dependents: List[str] = field(default_factory=list)


@dataclass
class PlanInfo:
    title: str
    name: str
    kind: str  # "tests_com" | "tests" | "scripts"
    model: str
    path: Optional[Path]
    rel_path: str
    cmd: List[str]
    summary: str
    lines: int
    cli_flags: List[str] = field(default_factory=list)
    apps: List[str] = field(default_factory=list)
    engines: List[str] = field(default_factory=list)
    last_log: str = "-"


@dataclass
class ModelInfo:
    name: str
    project_name: str
    mcu: str
    table_addr: str
    chips: Dict[str, int]
    meta_rel: str
    plans_com: List[PlanInfo] = field(default_factory=list)
    plans_wb: List[PlanInfo] = field(default_factory=list)


@dataclass
class WorkspaceCatalog:
    engines: Dict[str, List[ModuleInfo]]
    apps: List[ModuleInfo]
    models: List[ModelInfo]
    ops_plans: List[PlanInfo]
    scanned_at: str


def _first_doc_line(doc: Optional[str]) -> str:
    if not doc:
        return ""
    for line in doc.splitlines():
        text = line.strip().strip("-= ")
        if text:
            return text[:80]
    return ""


def _format_sig(node: ast.FunctionDef) -> str:
    args = [a.arg for a in node.args.posonlyargs + node.args.args]
    if node.args.vararg:
        args.append("*" + node.args.vararg.arg)
    for a in node.args.kwonlyargs:
        args.append(a.arg)
    if node.args.kwarg:
        args.append("**" + node.args.kwarg.arg)
    joined = ", ".join(args[:5]) + (", ..." if len(args) > 5 else "")
    return f"{node.name}({joined})"


def _parse_python_file(path: Path) -> Tuple[str, int, List[str], Set[str], List[str]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return "", lines, [], set(), []
    summary = _first_doc_line(ast.get_docstring(tree))
    exports: List[str] = []
    imports: Set[str] = set()
    flags: List[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            exports.append(f"class {node.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            exports.append(_format_sig(node))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod:
                imports.add(mod)
                for alias in node.names:
                    if alias.name != "*":
                        imports.add(f"{mod}.{alias.name}")
        elif isinstance(node, ast.Call):
            fn = node.func
            fn_name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            if fn_name == "add_argument":
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("-"):
                        flags.append(arg.value)
            elif fn_name == "guard_argv":
                for kw in node.keywords:
                    if kw.arg == "allow" and isinstance(kw.value, (ast.Tuple, ast.List)):
                        for elt in kw.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                flags.append(elt.value)
    unique_flags = list(dict.fromkeys(flags))
    return summary, lines, exports, imports, unique_flags


def _extract_direct_engines(imports: Set[str]) -> Set[str]:
    found: Set[str] = set()
    for imp in imports:
        head = imp.split(".", 1)[0]
        if head in ENGINE_META:
            found.add(head)
    return found


def _extract_app_refs(imports: Set[str], known_apps: Set[str]) -> List[str]:
    found: List[str] = []
    for imp in sorted(imports):
        if imp in known_apps:
            found.append(imp)
        elif imp.startswith("application."):
            parts = imp.split(".")
            for n in (3, 2):
                cand = ".".join(parts[:n])
                if cand in known_apps:
                    found.append(cand)
                    break
    return list(dict.fromkeys(found))


def _latest_log_time(log_dir: Path, stem: str) -> str:
    if not log_dir.is_dir():
        return "-"
    key = stem.lstrip("_")
    if key.startswith("test_"):
        key = key[5:]
    tokens = [t for t in key.split("_") if t]
    prefix = "_".join(tokens[:2]) if len(tokens) >= 2 else key
    best_mtime = 0.0
    try:
        with os.scandir(log_dir) as it:
            for entry in it:
                name = entry.name.lower()
                if not name.endswith(".log"):
                    continue
                if prefix and (prefix.lower() in name or key.lower() in name):
                    st = entry.stat()
                    if st.st_mtime > best_mtime:
                        best_mtime = st.st_mtime
    except OSError:
        return "-"
    if best_mtime <= 0:
        return "-"
    return datetime.fromtimestamp(best_mtime).strftime("%m-%d %H:%M")


def _human_title(stem: str, summary: str, folder: Path) -> str:
    if summary:
        return summary
    parts = stem.lstrip("_").split("_")
    if len(parts) >= 3 and parts[0] == "test" and parts[1].isdigit() and parts[2].isdigit():
        note_path = folder / f"{parts[1]}-{parts[2]}说明.txt"
        if note_path.is_file():
            first = note_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            if first:
                return first[0].strip()
        return f"{parts[1]}-{parts[2]} {' '.join(parts[3:])}".strip()
    return stem


def scan_workspace() -> WorkspaceCatalog:
    engines: Dict[str, List[ModuleInfo]] = {k: [] for k in ENGINE_ORDER}
    for eng in ENGINE_ORDER:
        eng_dir = ROOT / "src" / eng
        if not eng_dir.is_dir():
            continue
        for p in sorted(eng_dir.glob("*.py")):
            if p.name == "__init__.py":
                continue
            summary, lines, exports, imports, _ = _parse_python_file(p)
            mod_name = f"{eng}.{p.stem}"
            engines[eng].append(ModuleInfo(
                name=mod_name,
                path=p,
                rel_path=p.relative_to(ROOT).as_posix(),
                category="engine",
                group=eng,
                summary=summary or ENGINE_META[eng][0],
                lines=lines,
                exports=exports,
                imports=imports,
                engines=[eng],
            ))

    apps: List[ModuleInfo] = []
    app_dir = ROOT / "application"
    if app_dir.is_dir():
        for p in sorted(app_dir.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = p.relative_to(app_dir)
            if rel.as_posix() in ("__init__.py", "services/__init__.py", "debug/__init__.py"):
                continue
            if rel.as_posix() == "meter/__init__.py":
                mod_name, group = "application.meter", "领域能力"
            elif rel.parts[0] == "services":
                mod_name, group = f"application.services.{p.stem}", "编排服务"
            elif rel.parts[0] == "debug" or p.name == "execution.py":
                mod_name = "application.execution" if p.name == "execution.py" else f"application.debug.{p.stem}"
                group = "调试封装"
            else:
                mod_name, group = f"application.{p.stem}", "领域能力"
            summary, lines, exports, imports, _ = _parse_python_file(p)
            apps.append(ModuleInfo(
                name=mod_name,
                path=p,
                rel_path=p.relative_to(ROOT).as_posix(),
                category="app",
                group=group,
                summary=summary or mod_name,
                lines=lines,
                exports=exports,
                imports=imports,
            ))

    app_map = {a.name: a for a in apps}
    known_apps = set(app_map)
    direct_eng = {a.name: _extract_direct_engines(a.imports) for a in apps}
    app_deps = {a.name: set(_extract_app_refs(a.imports, known_apps)) - {a.name} for a in apps}

    def resolve_engines(name: str, seen: Set[str]) -> Set[str]:
        if name in seen:
            return set()
        seen.add(name)
        res = set(direct_eng.get(name, set()))
        for dep in app_deps.get(name, set()):
            res |= resolve_engines(dep, seen)
        return res

    for app in apps:
        resolved = resolve_engines(app.name, set())
        app.engines = [e for e in ENGINE_ORDER if e in resolved]

    apps.sort(key=lambda a: (APP_GROUP_ORDER.index(a.group), a.name))

    models: List[ModelInfo] = []
    project_dir = ROOT / "project"
    if project_dir.is_dir():
        for sub in sorted(p for p in project_dir.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
            metas = sorted(sub.glob("*.meta.json"))
            if not metas:
                continue
            meta_path = metas[0]
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
            except Exception:
                meta = {}
            env = meta.get("environment", {})
            tbl = meta.get("table", {})
            chips = dict(tbl.get("chips") or {})
            if not chips:
                if "af_manage" in tbl:
                    chips["管理芯"] = tbl["af_manage"]
                if "af_meter" in tbl:
                    chips["计量芯"] = tbl["af_meter"]
            model = ModelInfo(
                name=sub.name,
                project_name=env.get("PROJECT", sub.name),
                mcu=env.get("MCU", "-"),
                table_addr=tbl.get("addr_645", "-"),
                chips=chips,
                meta_rel=meta_path.relative_to(ROOT).as_posix(),
            )
            for kind, dirname, log_dir in (
                ("tests_com", "tests_com", sub / "tests_com" / "log"),
                ("tests", "tests", ROOT / "log"),
            ):
                tdir = sub / dirname
                if not tdir.is_dir():
                    continue
                for p in sorted(tdir.glob("*.py")):
                    if p.name == "__init__.py":
                        continue
                    summary, lines, _, imports, flags = _parse_python_file(p)
                    used_apps = _extract_app_refs(imports, known_apps)
                    used_engs = _extract_direct_engines(imports)
                    for aname in used_apps:
                        used_engs.update(app_map[aname].engines)
                    plan = PlanInfo(
                        title=_human_title(p.stem, summary, tdir),
                        name=p.name,
                        kind=kind,
                        model=sub.name,
                        path=p,
                        rel_path=p.relative_to(ROOT).as_posix(),
                        cmd=[sys.executable, str(p)],
                        summary=summary or _human_title(p.stem, summary, tdir),
                        lines=lines,
                        cli_flags=flags,
                        apps=used_apps,
                        engines=[e for e in ENGINE_ORDER if e in used_engs],
                        last_log=_latest_log_time(log_dir, p.stem),
                    )
                    if kind == "tests_com":
                        model.plans_com.append(plan)
                    else:
                        model.plans_wb.append(plan)
                    for aname in used_apps:
                        if plan.rel_path not in app_map[aname].dependents:
                            app_map[aname].dependents.append(plan.rel_path)
            models.append(model)

    ops_plans: List[PlanInfo] = []
    scripts_dir = ROOT / "scripts"
    if scripts_dir.is_dir():
        for p in sorted(scripts_dir.glob("*.py")):
            summary, lines, _, imports, flags = _parse_python_file(p)
            used_apps = _extract_app_refs(imports, known_apps)
            used_engs = _extract_direct_engines(imports)
            for aname in used_apps:
                used_engs.update(app_map[aname].engines)
            ops_plans.append(PlanInfo(
                title=summary or p.stem,
                name=p.name,
                kind="scripts",
                model="全局",
                path=p,
                rel_path=p.relative_to(ROOT).as_posix(),
                cmd=[sys.executable, str(p)],
                summary=summary or p.stem,
                lines=lines,
                cli_flags=flags,
                apps=used_apps,
                engines=[e for e in ENGINE_ORDER if e in used_engs],
            ))
    env_mod = ROOT / "application" / "debug" / "environment.py"
    if env_mod.is_file():
        ops_plans.append(PlanInfo(
            title="本机白盒调试环境与工具链核对",
            name="application.debug.environment",
            kind="scripts",
            model="全局",
            path=env_mod,
            rel_path="application/debug/environment.py",
            cmd=[sys.executable, "-m", "application.debug.environment"],
            summary="核对本机 GDB、J-Link、依赖包与 launch.json 一致性",
            lines=env_mod.read_text(encoding="utf-8-sig", errors="replace").count("\n") + 1,
            apps=["application.debug.environment"],
            engines=["common"],
        ))

    for eng, mods in engines.items():
        for m in mods:
            short = m.name.split(".", 1)[1]
            for a in apps:
                if m.name in a.imports or eng in a.imports and any(imp.endswith("." + short) for imp in a.imports):
                    m.dependents.append(a.name)

    return WorkspaceCatalog(
        engines=engines,
        apps=apps,
        models=models,
        ops_plans=ops_plans,
        scanned_at=datetime.now().strftime("%H:%M:%S"),
    )


class StartApp:
    def __init__(self, catalog: WorkspaceCatalog, save_log: bool = True):
        self.catalog = catalog
        self.view = "plans"  # "engines" | "apps" | "plans"
        self.save_log = save_log  # 默认产生日志，按 l 切换
        self.conn = ConnStatus()
        self._conn_lock = threading.Lock()
        self._conn_thread: Optional[threading.Thread] = None
        self.engine_rows: List[Tuple[str, Optional[ModuleInfo]]] = []
        self.engine_idx = 0
        self.app_filter_idx = 0
        self.app_filters = ["全部", "meterlib", "swdbg", "common"]
        self.app_idx = 0
        self.model_idx = 0
        self.plan_tab_idx = 0
        self.plan_tabs = [("tests_com", "黑盒主力"), ("tests", "白盒参考"), ("scripts", "实机运维")]
        self.plan_idx = 0
        self.plan_filter = ""
        self.status = "就绪 · 方向键选择，Enter 直接启动测试方案"
        self.last_runs: Dict[str, Tuple[int, float, str]] = {}
        self._rebuild_engine_rows()

    def trigger_conn_check(self) -> None:
        if self._conn_thread is not None and self._conn_thread.is_alive():
            return
        model = self.current_model()
        m_name = model.name if model else ""
        with self._conn_lock:
            seq = self.conn.seq + 1
            self.conn = ConnStatus(
                state="checking",
                ports=list(self.conn.ports),
                detail="正在检测串口与电表应答...",
                checked_at=self.conn.checked_at,
                seq=seq,
            )

        def worker() -> None:
            res = _probe_connection_once(m_name)
            with self._conn_lock:
                res.seq = self.conn.seq + 1
                self.conn = res

        t = threading.Thread(target=worker, daemon=True)
        self._conn_thread = t
        t.start()

    def wait_conn_check(self) -> None:
        t = self._conn_thread
        if t is not None and t.is_alive():
            t.join(timeout=8.0)

    def conn_snapshot(self) -> ConnStatus:
        with self._conn_lock:
            return self.conn

    def _rebuild_engine_rows(self) -> None:
        rows: List[Tuple[str, Optional[ModuleInfo]]] = []
        for eng in ENGINE_ORDER:
            rows.append((eng, None))
            for mod in self.catalog.engines.get(eng, []):
                rows.append((eng, mod))
        self.engine_rows = rows
        if self.engine_idx >= len(rows):
            self.engine_idx = max(0, len(rows) - 1)

    def current_model(self) -> Optional[ModelInfo]:
        if not self.catalog.models:
            return None
        return self.catalog.models[self.model_idx % len(self.catalog.models)]

    def visible_apps(self) -> List[ModuleInfo]:
        flt = self.app_filters[self.app_filter_idx]
        if flt == "全部":
            return self.catalog.apps
        return [a for a in self.catalog.apps if flt in a.engines]

    def visible_plans(self) -> List[PlanInfo]:
        kind = self.plan_tabs[self.plan_tab_idx][0]
        if kind == "scripts":
            items = self.catalog.ops_plans
        else:
            model = self.current_model()
            if model is None:
                items = []
            else:
                items = model.plans_com if kind == "tests_com" else model.plans_wb
        if self.plan_filter:
            kw = self.plan_filter.lower()
            items = [p for p in items if kw in p.name.lower() or kw in p.title.lower() or kw in p.summary.lower()]
        return items

    def _clamp_indices(self) -> None:
        self.engine_idx = max(0, min(self.engine_idx, max(0, len(self.engine_rows) - 1)))
        apps = self.visible_apps()
        self.app_idx = max(0, min(self.app_idx, max(0, len(apps) - 1)))
        plans = self.visible_plans()
        self.plan_idx = max(0, min(self.plan_idx, max(0, len(plans) - 1)))

    def move(self, delta: int) -> None:
        if self.view == "engines" and self.engine_rows:
            self.engine_idx = (self.engine_idx + delta) % len(self.engine_rows)
        elif self.view == "apps":
            items = self.visible_apps()
            if items:
                self.app_idx = (self.app_idx + delta) % len(items)
        elif self.view == "plans":
            items = self.visible_plans()
            if items:
                self.plan_idx = (self.plan_idx + delta) % len(items)

    def _window(self, total: int, cursor: int, max_rows: int) -> Tuple[int, int]:
        if total <= max_rows:
            return 0, total
        half = max_rows // 2
        start = max(0, cursor - half)
        end = start + max_rows
        if end > total:
            end = total
            start = max(0, end - max_rows)
        return start, end

    def _render_header(self) -> Panel:
        model = self.current_model()
        m_txt = f"{model.name} ({model.table_addr})" if model else "未检测到型号"
        tabs = Text()
        for key, vid, label in (("1", "engines", "引擎"), ("2", "apps", "业务层"), ("3", "plans", "测试方案")):
            if self.view == vid:
                tabs.append(f" [{key}] {label} ", style="bold black on bright_cyan")
            else:
                tabs.append(f" [{key}] {label} ", style="dim white")
            tabs.append(" ")
        left = Text("⚡ Arale · start 控制台   ", style="bold bright_cyan")
        left.append("型号: ", style="dim")
        left.append(m_txt, style="bold bright_green")
        conn = self.conn_snapshot()
        left.append("   电表: ", style="dim")
        if conn.state == "ok":
            left.append(f"● {conn.port} 已连通", style="bold bright_green")
        elif conn.state == "checking":
            left.append("◌ 检测中...", style="bold bright_yellow")
        else:
            left.append("✖ 未连通", style="bold bright_red")
        left.append("   日志: ", style="dim")
        left.append("产生" if self.save_log else "不产生", style="bold bright_green" if self.save_log else "bold bright_yellow")
        grid = Table.grid(expand=True)
        grid.add_column(ratio=1)
        grid.add_column(justify="right")
        grid.add_row(left, tabs)
        return Panel(grid, box=box.ROUNDED, border_style="cyan", padding=(0, 1))

    def _render_footer(self) -> Panel:
        hints = Text()
        if self.view == "engines":
            hints.append("1/2/3", style="bold cyan")
            hints.append(" 切页 · ", style="dim")
            hints.append("↑/↓ j/k", style="bold cyan")
            hints.append(" 选择 · ", style="dim")
            hints.append("Enter", style="bold green")
            hints.append(" 看下属业务 · ", style="dim")
            hints.append("r", style="bold cyan")
            hints.append(" 重扫 · ", style="dim")
            hints.append("q", style="bold red")
            hints.append(" 退出", style="dim")
        elif self.view == "apps":
            hints.append("1/2/3", style="bold cyan")
            hints.append(" 切页 · ", style="dim")
            hints.append("↑/↓ j/k", style="bold cyan")
            hints.append(" 选择 · ", style="dim")
            hints.append("e", style="bold yellow")
            hints.append(" 按引擎过滤 · ", style="dim")
            hints.append("r", style="bold cyan")
            hints.append(" 重扫 · ", style="dim")
            hints.append("q", style="bold red")
            hints.append(" 退出", style="dim")
        else:
            hints.append("Enter", style="bold green")
            hints.append(" 启动 · ", style="dim")
            hints.append("a", style="bold green")
            hints.append(" 带参启动 · ", style="dim")
            hints.append("n", style="bold green")
            hints.append(" 新窗口跑 · ", style="dim")
            hints.append("t", style="bold yellow")
            hints.append(" 黑盒/白盒/运维 · ", style="dim")
            hints.append("m", style="bold yellow")
            hints.append(" 切型号 · ", style="dim")
            hints.append("l", style="bold yellow")
            hints.append(f" 日志:{'开' if self.save_log else '关'} · ", style="dim")
            hints.append("c", style="bold cyan")
            hints.append(" 测连接 · ", style="dim")
            hints.append("f", style="bold yellow")
            hints.append(" 筛选 · ", style="dim")
            hints.append("1/2/3", style="bold cyan")
            hints.append(" 切页 · ", style="dim")
            hints.append("q", style="bold red")
            hints.append(" 退出", style="dim")
        grid = Table.grid(expand=True)
        grid.add_column(ratio=1)
        grid.add_column(justify="right")
        grid.add_row(hints, Text(self.status, style="bright_yellow"))
        return Panel(grid, box=box.ROUNDED, border_style="bright_black", padding=(0, 1))

    def _render_engines(self, height: int) -> Tuple[Panel, Panel]:
        max_rows = max(6, height - 6)
        start, end = self._window(len(self.engine_rows), self.engine_idx, max_rows)
        table = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
        table.add_column("", width=2)
        table.add_column("引擎 / 模块", ratio=1, no_wrap=True)
        table.add_column("行数", justify="right", width=6)
        for idx in range(start, end):
            eng, mod = self.engine_rows[idx]
            selected = idx == self.engine_idx
            mark = "▶" if selected else " "
            if mod is None:
                mods = self.catalog.engines.get(eng, [])
                total_lines = sum(m.lines for m in mods)
                label = f"[{eng}] {ENGINE_META[eng][0]} ({len(mods)})"
                style = "bold black on bright_cyan" if selected else "bold bright_cyan"
                table.add_row(mark, label, str(total_lines), style=style)
            else:
                style = "bold black on cyan" if selected else "white"
                table.add_row(mark, f"  └─ {mod.name.split('.', 1)[1]}.py", str(mod.lines), style=style)
        left = Panel(
            table,
            title=f"底层引擎 (src/) · {self.engine_idx + 1}/{len(self.engine_rows)}",
            box=box.ROUNDED,
            border_style="cyan",
        )

        eng, mod = self.engine_rows[self.engine_idx]
        eng_apps = [a for a in self.catalog.apps if eng in a.engines]
        if mod is None:
            mods = self.catalog.engines.get(eng, [])
            body = Group(
                Text(f"引擎包: src/{eng}/", style="bold bright_cyan"),
                Text(f"定位: {ENGINE_META[eng][0]} — {ENGINE_META[eng][1]}", style="white"),
                Text(f"规模: {len(mods)} 个模块 · {sum(m.lines for m in mods)} 行代码", style="green"),
                Text(""),
                Text(f"支撑的业务层模块 ({len(eng_apps)} 个，按 Enter 跳转筛选):", style="bold yellow"),
                *[Text(f"  • [{a.group}] {a.name}  —  {a.summary[:36]}", style="white") for a in eng_apps[:16]],
                *( [Text(f"  … 其余 {len(eng_apps) - 16} 个模块", style="dim")] if len(eng_apps) > 16 else [] ),
            )
        else:
            body = Group(
                Text(f"模块: {mod.name}", style="bold bright_cyan"),
                Text(f"文件: {mod.rel_path} ({mod.lines} 行)", style="dim"),
                Text(f"说明: {mod.summary}", style="white"),
                Text(""),
                Text(f"公开接口 ({len(mod.exports)}):", style="bold green"),
                *( [Text(f"  • {e}", style="bright_white") for e in mod.exports[:14]] or [Text("  (无公开函数/类)", style="dim")] ),
                *( [Text(f"  … 其余 {len(mod.exports) - 14} 项", style="dim")] if len(mod.exports) > 14 else [] ),
                Text(""),
                Text(f"所属引擎下属业务 ({len(eng_apps)} 个，按 Enter 跳转):", style="bold yellow"),
                Text("  " + (", ".join(a.name.replace("application.", "") for a in eng_apps[:10]) or "无"), style="white"),
            )
        right = Panel(body, title="引擎与下属业务详情", box=box.ROUNDED, border_style="bright_blue")
        return left, right

    def _render_apps(self, height: int) -> Tuple[Panel, Panel]:
        items = self.visible_apps()
        flt = self.app_filters[self.app_filter_idx]
        max_rows = max(6, height - 6)
        start, end = self._window(len(items), self.app_idx, max_rows)
        table = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
        table.add_column("", width=2)
        table.add_column("分组", width=9)
        table.add_column("业务模块", ratio=1, no_wrap=True)
        table.add_column("底层引擎", width=16, no_wrap=True)
        for idx in range(start, end):
            app = items[idx]
            selected = idx == self.app_idx
            style = "bold black on bright_cyan" if selected else "white"
            short = app.name.replace("application.", "")
            eng_txt = ",".join(app.engines) or "-"
            table.add_row("▶" if selected else " ", app.group, short, eng_txt, style=style)
        left = Panel(
            table,
            title=f"通用业务层 (application/) · 引擎过滤: [{flt}] · {len(items)} 项",
            box=box.ROUNDED,
            border_style="cyan",
        )
        if not items:
            right = Panel(Text("当前过滤条件下无业务模块。", style="dim"), title="业务详情", box=box.ROUNDED)
            return left, right
        app = items[self.app_idx]
        body = Group(
            Text(f"模块: {app.name}", style="bold bright_cyan"),
            Text(f"分组: {app.group}  |  文件: {app.rel_path} ({app.lines} 行)", style="dim"),
            Text(f"依赖引擎: {', '.join(app.engines) or '无'}", style="bold yellow"),
            Text(f"说明: {app.summary}", style="white"),
            Text(""),
            Text(f"公开能力 ({len(app.exports)}):", style="bold green"),
            *( [Text(f"  • {e}", style="bright_white") for e in app.exports[:14]] or [Text("  (无公开函数/类)", style="dim")] ),
            *( [Text(f"  … 其余 {len(app.exports) - 14} 项", style="dim")] if len(app.exports) > 14 else [] ),
            Text(""),
            Text(f"调用本模块的测试方案 ({len(app.dependents)} 个):", style="bold magenta"),
            *( [Text(f"  • {p}", style="white") for p in app.dependents[:6]] or [Text("  (暂无直接调用)", style="dim")] ),
            *( [Text(f"  … 其余 {len(app.dependents) - 6} 个方案", style="dim")] if len(app.dependents) > 6 else [] ),
        )
        right = Panel(body, title="业务能力与调用详情", box=box.ROUNDED, border_style="bright_blue")
        return left, right

    def _render_plans(self, height: int) -> Tuple[Panel, Panel]:
        items = self.visible_plans()
        tab_kind, tab_label = self.plan_tabs[self.plan_tab_idx]
        max_rows = max(6, height - 8)
        start, end = self._window(len(items), self.plan_idx, max_rows)

        tab_bar = Text()
        for idx, (_, label) in enumerate(self.plan_tabs):
            if idx == self.plan_tab_idx:
                tab_bar.append(f" {label} ", style="bold black on bright_green")
            else:
                tab_bar.append(f" {label} ", style="dim")
            tab_bar.append(" ")
        if self.plan_filter:
            tab_bar.append(f"  筛选: '{self.plan_filter}'", style="bold yellow")

        table = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
        table.add_column("", width=2)
        table.add_column("方案脚本", ratio=1, no_wrap=True)
        table.add_column("最近记录", justify="right", width=11)
        for idx in range(start, end):
            plan = items[idx]
            selected = idx == self.plan_idx
            style = "bold black on bright_green" if selected else "white"
            last = plan.last_log
            if plan.rel_path in self.last_runs:
                rc, _, ts = self.last_runs[plan.rel_path]
                last = f"{'OK' if rc == 0 else f'E{rc}'} {ts}"
            table.add_row("▶" if selected else " ", plan.name, last, style=style)

        model = self.current_model()
        m_name = model.name if model else "-"
        title = f"测试方案 [{m_name} · {tab_label}] ({len(items)} 项)"
        left = Panel(Group(tab_bar, Text(""), table), title=title, box=box.ROUNDED, border_style="green")

        if not items:
            right = Panel(Text("当前分组/筛选下暂无测试方案。", style="dim"), title="方案详情", box=box.ROUNDED)
            return left, right

        plan = items[self.plan_idx]
        run_info = Text("本次会话尚未运行", style="dim")
        if plan.rel_path in self.last_runs:
            rc, elapsed, ts = self.last_runs[plan.rel_path]
            color = "bold green" if rc == 0 else "bold red"
            run_info = Text(f"最近运行 @ {ts} · 退出码 {rc} · 耗时 {elapsed:.1f}s", style=color)

        chip_str = ", ".join(f"{k}=0x{v:02X}" for k, v in model.chips.items()) if model else "-"
        cmd_preview = "python " + (f"-m {plan.name}" if "-m" in plan.cmd else plan.rel_path)
        conn = self.conn_snapshot()
        if conn.state == "ok":
            conn_line = Text(f"电表连接: 正常 ({conn.port} | 表钟 {conn.clock or '-'} | 检测 {conn.checked_at}，按 c 重测)", style="bold green")
        elif conn.state == "checking":
            conn_line = Text("电表连接: 正在自动检测串口与管理芯表钟应答...", style="bright_yellow")
        else:
            ports_hint = (" | 串口: " + ", ".join(conn.ports[:2])) if conn.ports else ""
            conn_line = Text(f"电表连接: 异常 — {conn.detail}{ports_hint} (按 c 重测)", style="bold red")
        log_mode = Text(
            "日志落盘: 开启（默认产生 .log / .json / .jsonl，按 l 关闭）"
            if self.save_log
            else "日志落盘: 关闭（RUNLOG_NO_FILE=1，仅终端输出不写日志文件，按 l 开启）",
            style="green" if self.save_log else "bright_yellow",
        )
        body = Group(
            Text(plan.title, style="bold bright_green"),
            Text(f"路径: {plan.rel_path} ({plan.lines} 行)", style="dim"),
            Text(f"命令: {cmd_preview}", style="bright_cyan"),
            conn_line,
            log_mode,
            run_info,
            Text(""),
            Text("当前表项目信息:", style="bold yellow"),
            Text(f"  型号: {model.name if model else '-'} | {model.project_name if model else '-'}", style="white"),
            Text(f"  芯片: {model.mcu if model else '-'} | 表号: {model.table_addr if model else '-'} | AF: {chip_str}", style="white"),
            Text(""),
            Text(f"可选命令行参数 ({len(plan.cli_flags)}):", style="bold cyan"),
            Text("  " + (" ".join(plan.cli_flags) if plan.cli_flags else "(默认无须额外参数)"), style="bright_white"),
            Text(""),
            Text(f"依赖业务层 ({len(plan.apps)}):", style="bold magenta"),
            Text("  " + (", ".join(a.replace("application.", "") for a in plan.apps[:10]) or "(直接调用引擎/白盒)"), style="white"),
            Text(f"涉及引擎: {', '.join(plan.engines) or '-'}", style="dim"),
        )
        right = Panel(body, title="选中测试方案详情（Enter 立即运行 / a 带参运行）", box=box.ROUNDED, border_style="bright_blue")
        return left, right

    def render(self, console: Console) -> Layout:
        self._clamp_indices()
        height = max(20, console.size.height)
        layout = Layout()
        layout.split_column(
            Layout(self._render_header(), name="header", size=3),
            Layout(name="body", ratio=1),
            Layout(self._render_footer(), name="footer", size=3),
        )
        if self.view == "engines":
            left, right = self._render_engines(height)
        elif self.view == "apps":
            left, right = self._render_apps(height)
        else:
            left, right = self._render_plans(height)
        layout["body"].split_row(Layout(left, ratio=45), Layout(right, ratio=55))
        return layout


def _read_key() -> Optional[str]:
    if msvcrt is None or not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        code = msvcrt.getwch()
        return {"H": "UP", "P": "DOWN", "I": "PGUP", "Q": "PGDN", "G": "HOME", "O": "END"}.get(code)
    return ch


def _child_env(save_log: bool) -> Dict[str, str]:
    env = _ensure_pythonpath_env(os.environ.copy())
    if save_log:
        env.pop("RUNLOG_NO_FILE", None)
    else:
        env["RUNLOG_NO_FILE"] = "1"
    return env


def _run_plan_foreground(console: Console, plan: PlanInfo, ask_args: bool, save_log: bool) -> Tuple[int, float]:
    extra: List[str] = []
    console.clear()
    log_tag = "[green]产生日志[/]" if save_log else "[yellow]不产生日志 (RUNLOG_NO_FILE=1)[/]"
    console.print(Panel(
        f"[bold bright_green]{plan.title}[/]\n[dim]{plan.rel_path}[/]  |  {log_tag}",
        title="启动测试方案",
        border_style="green",
    ))
    if ask_args:
        if plan.cli_flags:
            console.print(f"[cyan]可用参数参考：[/]{' '.join(plan.cli_flags)}")
        try:
            raw = input("追加命令行参数（直接回车 = 不追加，输入 :cancel 取消）：").strip()
        except (EOFError, KeyboardInterrupt):
            return 130, 0.0
        if raw == ":cancel":
            return 0, 0.0
        if raw:
            extra = shlex.split(raw, posix=False)
    cmd = plan.cmd + extra
    console.print(f"[dim]执行命令: {' '.join(cmd)}[/]\n")
    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), env=_child_env(save_log))
        rc = proc.returncode
    except KeyboardInterrupt:
        rc = 130
    elapsed = time.monotonic() - started
    color = "green" if rc == 0 else "red"
    console.print(f"\n[{color}]=== 执行结束 | 退出码: {rc} | 耗时: {elapsed:.1f}s ===[/]")
    console.print("[dim]按任意键返回 start 控制台...[/]")
    if msvcrt is not None:
        while msvcrt.kbhit():
            msvcrt.getwch()
        msvcrt.getwch()
    else:
        try:
            input()
        except (EOFError, KeyboardInterrupt):
            pass
    return rc, elapsed


def _launch_plan_new_window(plan: PlanInfo, save_log: bool) -> None:
    cmd_str = subprocess.list2cmdline(plan.cmd)
    env = _child_env(save_log)
    if os.name == "nt":
        subprocess.Popen(
            ["cmd", "/k", f"chcp 65001 >nul & cd /d \"{ROOT}\" & {cmd_str}"],
            env=env,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
    else:
        subprocess.Popen(plan.cmd, cwd=str(ROOT), env=env)


def _print_once(console: Console, catalog: WorkspaceCatalog) -> int:
    eng_table = Table(title="底层引擎 (src/)", box=box.ROUNDED)
    eng_table.add_column("引擎", style="bold cyan")
    eng_table.add_column("模块数", justify="right")
    eng_table.add_column("总行数", justify="right")
    eng_table.add_column("说明")
    for eng in ENGINE_ORDER:
        mods = catalog.engines.get(eng, [])
        eng_table.add_row(eng, str(len(mods)), str(sum(m.lines for m in mods)), ENGINE_META[eng][1])
    console.print(eng_table)

    app_table = Table(title=f"通用业务层 (application/ · {len(catalog.apps)} 项)", box=box.ROUNDED)
    app_table.add_column("分组", style="yellow")
    app_table.add_column("模块", style="cyan")
    app_table.add_column("依赖引擎", style="green")
    app_table.add_column("说明")
    for a in catalog.apps:
        app_table.add_row(a.group, a.name, ",".join(a.engines) or "-", a.summary[:50])
    console.print(app_table)

    for m in catalog.models:
        console.print(f"[bold green]型号 {m.name}[/] ({m.project_name} | 表号 {m.table_addr}): "
                      f"黑盒 {len(m.plans_com)} 项 / 白盒 {len(m.plans_wb)} 项 / 实机运维 {len(catalog.ops_plans)} 项")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Arale 全屏 TUI 控制台 (start)")
    parser.add_argument("--once", action="store_true", help="单次打印引擎、业务层与方案总览后退出")
    parser.add_argument("--no-log", action="store_true", help="启动时默认关闭测试方案日志落盘（默认开启）")
    args = parser.parse_args(argv)

    console = Console()
    catalog = scan_workspace()
    if args.once:
        return _print_once(console, catalog)

    app = StartApp(catalog, save_log=not args.no_log)
    last_ports = _list_com_devices()  # 记录当前串口列表，用于无入侵热插拔检测
    last_port_poll = time.monotonic()
    app.trigger_conn_check()
    pending_action: Optional[Tuple[str, Optional[PlanInfo]]] = None

    while True:
        last_size = console.size
        last_conn_seq = app.conn_snapshot().seq
        with Live(app.render(console), console=console, screen=True, auto_refresh=False, transient=True) as live:
            while True:
                need_redraw = False
                key = _read_key()
                while key is not None:
                    low = key.lower() if len(key) == 1 else key
                    if low in ("q", "\x03"):
                        return 0
                    elif low == "1":
                        app.view, app.status, need_redraw = "engines", "视图: 底层引擎", True
                    elif low == "2":
                        app.view, app.status, need_redraw = "apps", "视图: 通用业务层", True
                    elif low == "3":
                        app.view, app.status, need_redraw = "plans", "视图: 测试方案", True
                    elif low in ("UP", "k"):
                        app.move(-1)
                        need_redraw = True
                    elif low in ("DOWN", "j"):
                        app.move(1)
                        need_redraw = True
                    elif low == "PGUP":
                        app.move(-8)
                        need_redraw = True
                    elif low == "PGDN":
                        app.move(8)
                        need_redraw = True
                    elif low == "r":
                        app.catalog = scan_workspace()
                        app._rebuild_engine_rows()
                        app.trigger_conn_check()
                        app.status, need_redraw = f"已重新扫描并重测连接 ({app.catalog.scanned_at})", True
                    elif low == "c":
                        app.trigger_conn_check()
                        app.status, need_redraw = "正在重新检测电表连接...", True
                    elif low == "l":
                        app.save_log = not app.save_log
                        app.status = "已开启日志落盘（默认）" if app.save_log else "已关闭日志落盘（仅终端显示）"
                        need_redraw = True
                    elif low == "e" and app.view == "apps":
                        app.app_filter_idx = (app.app_filter_idx + 1) % len(app.app_filters)
                        app.app_idx = 0
                        app.status, need_redraw = f"业务过滤: {app.app_filters[app.app_filter_idx]}", True
                    elif low == "t" and app.view == "plans":
                        app.plan_tab_idx = (app.plan_tab_idx + 1) % len(app.plan_tabs)
                        app.plan_idx = 0
                        app.status, need_redraw = f"方案分组: {app.plan_tabs[app.plan_tab_idx][1]}", True
                    elif low == "m" and app.view == "plans" and app.catalog.models:
                        app.model_idx = (app.model_idx + 1) % len(app.catalog.models)
                        app.plan_idx = 0
                        cur = app.current_model()
                        app.trigger_conn_check()
                        app.status, need_redraw = f"切换型号: {cur.name if cur else '-'}（正在重测连接）", True
                    elif low == "f" and app.view == "plans":
                        pending_action = ("filter", None)
                        break
                    elif low == "\x1b" and app.view == "plans" and app.plan_filter:
                        app.plan_filter = ""
                        app.plan_idx = 0
                        app.status, need_redraw = "已清空筛选", True
                    elif low in ("\r", "\n"):
                        if app.view == "engines" and app.engine_rows:
                            eng, _ = app.engine_rows[app.engine_idx]
                            app.view = "apps"
                            app.app_filter_idx = app.app_filters.index(eng) if eng in app.app_filters else 0
                            app.app_idx = 0
                            app.status, need_redraw = f"已定位 [{eng}] 下属业务层", True
                        elif app.view == "plans":
                            plans = app.visible_plans()
                            if plans:
                                pending_action = ("run", plans[app.plan_idx])
                                break
                    elif low == "a" and app.view == "plans":
                        plans = app.visible_plans()
                        if plans:
                            pending_action = ("run_args", plans[app.plan_idx])
                            break
                    elif low == "n" and app.view == "plans":
                        plans = app.visible_plans()
                        if plans:
                            plan = plans[app.plan_idx]
                            app.wait_conn_check()
                            _launch_plan_new_window(plan, app.save_log)
                            app.status, need_redraw = f"已在新窗口启动: {plan.name}", True
                    key = _read_key()

                if pending_action is not None:
                    break
                now_m = time.monotonic()
                if now_m - last_port_poll >= 2.0:  # 仅查询系统串口清单，不打开串口，零冲突
                    last_port_poll = now_m
                    cur_ports = _list_com_devices()
                    if cur_ports != last_ports:
                        last_ports = cur_ports
                        app.trigger_conn_check()
                        app.status = "检测到串口热插拔变动，正在自动重测连接..."
                        need_redraw = True
                cur_seq = app.conn_snapshot().seq
                if cur_seq != last_conn_seq:
                    last_conn_seq = cur_seq
                    need_redraw = True
                if console.size != last_size:
                    last_size = console.size
                    need_redraw = True
                if need_redraw:
                    live.update(app.render(console), refresh=True)
                time.sleep(0.05)

        if pending_action is None:
            return 0
        action, target = pending_action
        pending_action = None
        if action == "filter":
            console.clear()
            try:
                kw = input("输入筛选关键字（留空清除筛选）：").strip()
            except (EOFError, KeyboardInterrupt):
                kw = app.plan_filter
            app.plan_filter = kw
            app.plan_idx = 0
            app.status = f"筛选: '{kw}'" if kw else "已清空筛选"
        elif action in ("run", "run_args") and target is not None:
            app.wait_conn_check()  # 避免与后台探活抢占同一串口
            rc, elapsed = _run_plan_foreground(console, target, ask_args=(action == "run_args"), save_log=app.save_log)
            app.last_runs[target.rel_path] = (rc, elapsed, datetime.now().strftime("%H:%M"))
            app.catalog = scan_workspace()
            app._rebuild_engine_rows()
            last_ports = _list_com_devices()
            last_port_poll = time.monotonic()
            app.trigger_conn_check()
            app.status = f"上次运行 {target.name}: 退出码 {rc} ({elapsed:.1f}s)"


if __name__ == "__main__":
    raise SystemExit(main())
