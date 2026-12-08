#!/usr/bin/env python3
"""Arale 全屏 TUI 备用控制台：复用 ui.core 共用核查看引擎、业务层与测试方案。"""
from __future__ import annotations

import argparse
from datetime import datetime
import shlex
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from rich import box
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ui.core import (
    ConnStatus,
    ENGINE_META,
    ENGINE_ORDER,
    FlowStep,
    LiveRunSession,
    ModelInfo,
    ModuleInfo,
    PlanInfo,
    WorkspaceCatalog,
    list_com_devices as _list_com_devices,
    probe_connection_once as _probe_connection_once,
    scan_workspace,
)

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore


class StartApp:
    def __init__(self, catalog: WorkspaceCatalog, save_log: bool = True):
        self.catalog = catalog
        self.view = "plans"  # "engines" | "apps" | "plans"
        self.save_log = save_log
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
        self.status = "就绪 · 方向键选择，Enter 新开黑窗运行并在右侧实时监控"
        self.status_style = "bright_yellow"
        self.last_runs: Dict[str, Tuple[int, float, str]] = {}
        self.active_run: Optional[LiveRunSession] = None
        self.sessions: Dict[str, LiveRunSession] = {}
        self.right_mode = "monitor"  # "monitor" | "detail"
        self.data_views = [("data", "结构化数据"), ("frames", "原始帧流"), ("events", "事件日志")]
        self.data_view_idx = 0
        self.data_scroll = 0
        self._rebuild_engine_rows()

    def set_status(self, msg: str, style: str = "bright_yellow") -> None:
        self.status = msg
        self.status_style = style

    def has_active_run(self) -> bool:
        return self.active_run is not None and self.active_run.is_running

    def start_plan(self, plan: PlanInfo, extra_args: Optional[List[str]] = None) -> bool:
        if self.has_active_run():
            self.set_status("当前已有测试占用串口，请先等待或按 x 终止", "bold red")
            return False
        self.wait_conn_check()
        cmd = plan.cmd + list(extra_args or [])
        model = self.current_model()
        sess = LiveRunSession(plan, cmd, self.save_log, open_console=True, model_name=model.name if model else None)
        sess.start()
        self.active_run = sess
        self.sessions[plan.rel_path] = sess
        self.right_mode = "monitor"
        self.data_scroll = 0
        self.set_status(f"已另开黑窗运行: {plan.name}（右侧实时监控，按 x 终止）", "bold bright_green")
        return True

    def stop_active_run(self) -> bool:
        if not self.has_active_run() or self.active_run is None:
            self.set_status("当前没有运行中的测试任务", "dim")
            return False
        plan = self.active_run.plan
        self.active_run.stop()
        self.last_runs[plan.rel_path] = (-1, self.active_run.elapsed(), datetime.now().strftime("%H:%M"))
        self.active_run = None
        self.trigger_conn_check()
        self.set_status(f"已终止 {plan.name} 并释放串口", "bold red")
        return True

    def poll_active_run(self) -> bool:
        sess = self.active_run
        if sess is None:
            return False
        sess.poll()
        if not sess.is_running:
            rc = sess.returncode if sess.returncode is not None else -1
            el = sess.elapsed()
            self.last_runs[sess.plan.rel_path] = (rc, el, datetime.now().strftime("%H:%M"))
            self.active_run = None
            self.catalog = scan_workspace()
            self._rebuild_engine_rows()
            self.trigger_conn_check()
            self.set_status(
                f"{sess.plan.name} 运行结束: 退出码 {rc} ({el:.1f}s)",
                "bold green" if rc == 0 else "bold red",
            )
            return True
        return False

    def jump_to_active_run(self) -> bool:
        sess = self.active_run
        if sess is None:
            return False
        self.view = "plans"
        self.plan_filter = ""
        for idx, (k, _) in enumerate(self.plan_tabs):
            if k == sess.plan.kind:
                self.plan_tab_idx = idx
                break
        plans = self.visible_plans()
        for idx, p in enumerate(plans):
            if p.rel_path == sess.plan.rel_path:
                self.plan_idx = idx
                self.right_mode = "monitor"
                self.set_status(f"已定位运行中方案: {p.name}", "bright_cyan")
                return True
        return False

    def trigger_conn_check(self) -> None:
        if self.has_active_run():
            return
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
            items = [] if model is None else (model.plans_com if kind == "tests_com" else model.plans_wb)
        if self.plan_filter:
            kw = self.plan_filter.lower()
            items = [p for p in items if kw in p.name.lower() or kw in p.title.lower() or kw in p.summary.lower()]
        return items

    def _clamp_indices(self) -> None:
        self.engine_idx = max(0, min(self.engine_idx, max(0, len(self.engine_rows) - 1)))
        self.app_idx = max(0, min(self.app_idx, max(0, len(self.visible_apps()) - 1)))
        self.plan_idx = max(0, min(self.plan_idx, max(0, len(self.visible_plans()) - 1)))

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
        start = max(0, cursor - max_rows // 2)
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
            style = "bold black on bright_cyan" if self.view == vid else "dim white"
            tabs.append(f" [{key}] {label} ", style=style)
            tabs.append(" ")
        left = Text("⚡ Arale · TUI 备用控制台   ", style="bold bright_cyan")
        left.append("型号: ", style="dim")
        left.append(m_txt, style="bold bright_green")
        if self.has_active_run() and self.active_run is not None:
            left.append("   ▶ 运行中: ", style="bold bright_yellow")
            left.append(f"{self.active_run.plan.name} ({self.active_run.elapsed():.1f}s)", style="bold yellow")
        else:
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
            for k, txt, st in (("1/2/3", " 切页 · ", "bold cyan"), ("↑/↓ j/k", " 选择 · ", "bold cyan"), ("Enter", " 看下属业务 · ", "bold green"), ("r", " 重扫 · ", "bold cyan"), ("q", " 退出", "bold red")):
                hints.append(k, style=st)
                hints.append(txt, style="dim")
        elif self.view == "apps":
            for k, txt, st in (("1/2/3", " 切页 · ", "bold cyan"), ("↑/↓ j/k", " 选择 · ", "bold cyan"), ("e", " 按引擎过滤 · ", "bold yellow"), ("r", " 重扫 · ", "bold cyan"), ("q", " 退出", "bold red")):
                hints.append(k, style=st)
                hints.append(txt, style="dim")
        else:
            for k, txt, st in (
                ("Enter", " 黑窗运行 · ", "bold green"), ("a", " 带参 · ", "bold green"),
                ("x", " 终止 · ", "bold red"), ("d", " 数据/帧流/事件 · ", "bold cyan"),
                ("v", " 看板/详情 · ", "bold cyan"), ("[/]", " 翻页 · ", "bold cyan"),
                ("t/m/f", " 切换/筛选 · ", "bold yellow"), ("l", f" 日志:{'开' if self.save_log else '关'} · ", "bold yellow"),
                ("c", " 测连接 · ", "bold cyan"), ("q", " 退出", "bold red"),
            ):
                hints.append(k, style=st)
                hints.append(txt, style="dim")
        grid = Table.grid(expand=True)
        grid.add_column(ratio=1)
        grid.add_column(justify="right")
        grid.add_row(hints, Text(self.status, style=self.status_style))
        return Panel(grid, box=box.ROUNDED, border_style="bright_black", padding=(0, 1))

    def _render_engines(self, height: int) -> Tuple[Panel, Panel]:
        start, end = self._window(len(self.engine_rows), self.engine_idx, max(6, height - 6))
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
                style = "bold black on bright_cyan" if selected else "bold bright_cyan"
                table.add_row(mark, f"[{eng}] {ENGINE_META[eng][0]} ({len(mods)})", str(sum(m.lines for m in mods)), style=style)
            else:
                table.add_row(mark, f"  └─ {mod.name.split('.', 1)[1]}.py", str(mod.lines), style="bold black on cyan" if selected else "white")
        left = Panel(table, title=f"底层引擎 (src/) · {self.engine_idx + 1}/{len(self.engine_rows)}", box=box.ROUNDED, border_style="cyan")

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
                *([Text(f"  … 其余 {len(eng_apps) - 16} 个模块", style="dim")] if len(eng_apps) > 16 else []),
            )
        else:
            body = Group(
                Text(f"模块: {mod.name}", style="bold bright_cyan"),
                Text(f"文件: {mod.rel_path} ({mod.lines} 行)", style="dim"),
                Text(f"说明: {mod.summary}", style="white"),
                Text(""),
                Text(f"公开接口 ({len(mod.exports)}):", style="bold green"),
                *([Text(f"  • {e}", style="bright_white") for e in mod.exports[:14]] or [Text("  (无公开函数/类)", style="dim")]),
                *([Text(f"  … 其余 {len(mod.exports) - 14} 项", style="dim")] if len(mod.exports) > 14 else []),
                Text(""),
                Text(f"所属引擎下属业务 ({len(eng_apps)} 个，按 Enter 跳转):", style="bold yellow"),
                Text("  " + (", ".join(a.name.replace("application.", "") for a in eng_apps[:10]) or "无"), style="white"),
            )
        return left, Panel(body, title="引擎与下属业务详情", box=box.ROUNDED, border_style="bright_blue")

    def _render_apps(self, height: int) -> Tuple[Panel, Panel]:
        items = self.visible_apps()
        flt = self.app_filters[self.app_filter_idx]
        start, end = self._window(len(items), self.app_idx, max(6, height - 6))
        table = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
        table.add_column("", width=2)
        table.add_column("分组", width=9)
        table.add_column("业务模块", ratio=1, no_wrap=True)
        table.add_column("底层引擎", width=16, no_wrap=True)
        for idx in range(start, end):
            app = items[idx]
            selected = idx == self.app_idx
            table.add_row("▶" if selected else " ", app.group, app.name.replace("application.", ""), ",".join(app.engines) or "-", style="bold black on bright_cyan" if selected else "white")
        left = Panel(table, title=f"通用业务层 (application/) · 引擎过滤: [{flt}] · {len(items)} 项", box=box.ROUNDED, border_style="cyan")
        if not items:
            return left, Panel(Text("当前过滤条件下无业务模块。", style="dim"), title="业务详情", box=box.ROUNDED)
        app = items[self.app_idx]
        body = Group(
            Text(f"模块: {app.name}", style="bold bright_cyan"),
            Text(f"分组: {app.group}  |  文件: {app.rel_path} ({app.lines} 行)", style="dim"),
            Text(f"依赖引擎: {', '.join(app.engines) or '无'}", style="bold yellow"),
            Text(f"说明: {app.summary}", style="white"),
            Text(""),
            Text(f"公开能力 ({len(app.exports)}):", style="bold green"),
            *([Text(f"  • {e}", style="bright_white") for e in app.exports[:14]] or [Text("  (无公开函数/类)", style="dim")]),
            *([Text(f"  … 其余 {len(app.exports) - 14} 项", style="dim")] if len(app.exports) > 14 else []),
            Text(""),
            Text(f"调用本模块的测试方案 ({len(app.dependents)} 个):", style="bold magenta"),
            *([Text(f"  • {p}", style="white") for p in app.dependents[:6]] or [Text("  (暂无直接调用)", style="dim")]),
            *([Text(f"  … 其余 {len(app.dependents) - 6} 个方案", style="dim")] if len(app.dependents) > 6 else []),
        )
        return left, Panel(body, title="业务能力与调用详情", box=box.ROUNDED, border_style="bright_blue")

    def _render_plan_monitor(self, plan: PlanInfo, sess: LiveRunSession, height: int) -> Layout:
        snap = sess.snapshot()
        state = snap["state"]
        badge_txt, badge_style, border_style = {
            "running": ("● 运行中", "bold bright_yellow", "yellow"),
            "ok": ("✔ 已完成", "bold bright_green", "green"),
            "fail": (f"✖ 异常(E{snap['returncode']})", "bold bright_red", "red"),
            "stopped": ("■ 已终止", "bold red", "red"),
        }.get(state, ("● 状态", "white", "cyan"))

        meta = Text()
        meta.append(f"{plan.name}  ", style="bold bright_white")
        meta.append(f"{badge_txt} {snap['elapsed']:.1f}s", style=badge_style)
        meta.append(f"  |  串口: {snap['port'] or '-'}", style="cyan")
        if snap["meter_clock"]:
            meta.append(f"  |  表钟: {snap['meter_clock']}", style="bright_white")
        if snap["in_factory"] is not None:
            meta.append("  |  厂内: ", style="dim")
            meta.append("是" if snap["in_factory"] else "否", style="bold yellow" if snap["in_factory"] else "green")
        meta.append(f"  |  帧: TX {snap['tx_count']} / RX {snap['rx_count']}", style="bright_cyan")

        sub = Text()
        sub.append(f"启动 {snap['started_at']}  ·  ", style="dim")
        sub.append(f"日志: {snap['log_path'] or ('开启' if sess.save_log else '不落盘')}", style="dim")
        if snap["error_msg"]:
            sub.append(f"  ·  错误: {snap['error_msg'][:60]}", style="bold red")
        summary_panel = Panel(Group(meta, sub), title="实时运行监控（v 切详情 / x 终止 / d 切数据视图）", box=box.ROUNDED, border_style=border_style, padding=(0, 1))

        body_h = max(12, height - 10)
        flow_h = max(7, min(14, int(body_h * 0.42)))
        data_h = max(6, body_h - flow_h)

        steps: List[FlowStep] = snap["steps"]
        avail = max(3, flow_h - 2)
        max_steps = max(2, (avail + 1) // 2)
        if len(steps) > max_steps:
            max_steps = max(2, (avail - 1 + 1) // 2)
        vis_steps = steps[-max_steps:]
        flow_lines: List[Text] = []
        if len(steps) > len(vis_steps):
            flow_lines.append(Text(f"  ⋮ 已折叠前 {len(steps) - len(vis_steps)} 步", style="dim"))
        for idx, st in enumerate(vis_steps):
            icon, icon_style = {
                "ok": ("✔", "bold bright_green"),
                "running": ("▶", "bold bright_yellow"),
                "fail": ("✖", "bold bright_red"),
                "pending": ("○", "dim"),
                "skipped": ("–", "dim"),
            }.get(st.status, ("○", "dim"))
            ln = Text()
            ln.append(f" {icon} ", style=icon_style)
            title_st = "bold bright_white" if st.status == "running" else ("bold red" if st.status == "fail" else ("dim" if st.status in ("pending", "skipped") else "white"))
            ln.append(st.title, style=title_st)
            if st.count > 1:
                ln.append(f" ×{st.count}", style="dim cyan")
            if st.detail:
                ln.append(f"  —  {st.detail[:52]}", style="bright_yellow" if st.status == "running" else ("red" if st.status == "fail" else "dim"))
            if st.elapsed is not None:
                ln.append(f"  ({st.elapsed:.2f}s)", style="dim")
            flow_lines.append(ln)
            if idx < len(vis_steps) - 1:
                flow_lines.append(Text(" │", style="dim cyan"))
        step_done = snap.get("step_done", sum(1 for s in steps if s.status in ("ok", "fail")))
        flow_panel = Panel(Group(*flow_lines), title=f"步骤流程图 ({step_done}/{len(steps)} 步)", box=box.ROUNDED, border_style="cyan", padding=(0, 1))

        view_key, _ = self.data_views[self.data_view_idx]
        dtab = Text()
        for idx, (_, label) in enumerate(self.data_views):
            dtab.append(f" {label} ", style="bold black on bright_cyan" if idx == self.data_view_idx else "dim")
            dtab.append(" ")
        max_rows = max(4, data_h - 5)

        if view_key == "data":
            rows = snap["data_rows"]
            total = len(rows)
            scroll = min(self.data_scroll, max(0, total - max_rows))
            end = total - scroll
            tbl = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
            for col, w, j in (("时刻", 8, "left"), ("芯片", 6, "left"), ("OAD/项", 10, "left"), ("含义", 14, "left")):
                tbl.add_column(col, width=w, justify=j, no_wrap=True)
            tbl.add_column("数值 / 结果", ratio=1, no_wrap=True)
            tbl.add_column("原始 / 耗时", width=18, justify="right", no_wrap=True)
            for r in rows[max(0, end - max_rows):end]:
                tbl.add_row(r.clock, r.chip, r.oad, r.label, r.value, r.extra, style=r.style)
            content = Group(dtab, tbl if rows else Text("等待业务数据返回...", style="dim"))
        elif view_key == "frames":
            rows = snap["frame_rows"]
            total = len(rows)
            scroll = min(self.data_scroll, max(0, total - max_rows))
            end = total - scroll
            tbl = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
            for col, w, j in (("时刻", 8, "left"), ("方向", 8, "left"), ("协议", 4, "left"), ("对象", 12, "left"), ("长度/耗时", 12, "right")):
                tbl.add_column(col, width=w, justify=j, no_wrap=True)
            tbl.add_column("HEX 帧摘要", ratio=1, no_wrap=True)
            for r in rows[max(0, end - max_rows):end]:
                tbl.add_row(r.clock, r.direction, r.protocol, r.target, r.length, r.hex_str[:46], style=r.style)
            content = Group(dtab, tbl if rows else Text("等待串口帧收发...", style="dim"))
        else:
            rows = snap["event_rows"]
            total = len(rows)
            scroll = min(self.data_scroll, max(0, total - max_rows))
            end = total - scroll
            lines = []
            for r in rows[max(0, end - max_rows):end]:
                ln = Text()
                ln.append(f"{r.clock} ", style="dim")
                ln.append(f"[{r.tag:<4}] ", style="bold cyan")
                ln.append(r.text, style=r.style)
                lines.append(ln)
            content = Group(dtab, *(lines or [Text("等待运行事件...", style="dim")]))

        scroll_tag = f"自动跟随 · 共 {total} 条" if scroll == 0 else f"已上翻 -{scroll} 行（按 0 回底部）· 共 {total} 条"
        data_panel = Panel(content, title=f"数据产出 ({scroll_tag})", box=box.ROUNDED, border_style="bright_blue", padding=(0, 1))
        right_layout = Layout(name="right_monitor")
        right_layout.split_column(Layout(summary_panel, size=4), Layout(flow_panel, size=flow_h), Layout(data_panel, ratio=1))
        return right_layout

    def _render_plans(self, height: int) -> Tuple[Panel, Any]:
        items = self.visible_plans()
        _, tab_label = self.plan_tabs[self.plan_tab_idx]
        start, end = self._window(len(items), self.plan_idx, max(6, height - 8))

        tab_bar = Text()
        for idx, (_, label) in enumerate(self.plan_tabs):
            tab_bar.append(f" {label} ", style="bold black on bright_green" if idx == self.plan_tab_idx else "dim")
            tab_bar.append(" ")
        if self.plan_filter:
            tab_bar.append(f"  筛选: '{self.plan_filter}'", style="bold yellow")

        table = Table(box=None, expand=True, show_header=True, header_style="bold dim", pad_edge=False)
        table.add_column("", width=2)
        table.add_column("方案脚本", ratio=1, no_wrap=True)
        table.add_column("状态/记录", justify="right", width=11)
        active_rel = self.active_run.plan.rel_path if self.has_active_run() and self.active_run else None
        for idx in range(start, end):
            plan = items[idx]
            selected = idx == self.plan_idx
            is_act = plan.rel_path == active_rel
            style = "bold black on bright_green" if selected else ("bold bright_yellow" if is_act else "white")
            last = plan.last_log
            if is_act and self.active_run is not None:
                last = f"● {self.active_run.elapsed():.0f}s"
            elif plan.rel_path in self.last_runs:
                rc, _, ts = self.last_runs[plan.rel_path]
                last = f"{'OK' if rc == 0 else f'E{rc}'} {ts}"
            table.add_row("▶" if selected else ("●" if is_act else " "), plan.name, last, style=style)

        model = self.current_model()
        left = Panel(Group(tab_bar, Text(""), table), title=f"测试方案 [{model.name if model else '-'} · {tab_label}] ({len(items)} 项)", box=box.ROUNDED, border_style="green")
        if not items:
            return left, Panel(Text("当前分组/筛选下暂无测试方案。", style="dim"), title="方案详情", box=box.ROUNDED)

        plan = items[self.plan_idx]
        sess = self.sessions.get(plan.rel_path)
        if sess is not None and self.right_mode == "monitor":
            return left, self._render_plan_monitor(plan, sess, height)

        run_info = Text("本次会话尚未运行", style="dim")
        if plan.rel_path in self.last_runs:
            rc, elapsed, ts = self.last_runs[plan.rel_path]
            run_info = Text(f"最近运行 @ {ts} · 退出码 {rc} · 耗时 {elapsed:.1f}s（按 v 查看流程与数据）", style="bold green" if rc == 0 else "bold red")

        chip_str = ", ".join(f"{k}=0x{v:02X}" for k, v in model.chips.items()) if model else "-"
        cmd_preview = "python " + (f"-m {plan.name}" if "-m" in plan.cmd else plan.rel_path)
        conn = self.conn_snapshot()
        if self.has_active_run() and self.active_run is not None:
            conn_line = Text(f"串口占用中: {self.active_run.plan.name} ({self.active_run.elapsed():.1f}s) · 按 g 跳回实时看板 / 按 x 终止", style="bold bright_yellow")
        elif conn.state == "ok":
            conn_line = Text(f"电表连接: 正常 ({conn.port} | 表钟 {conn.clock or '-'} | 检测 {conn.checked_at}，按 c 重测)", style="bold green")
        elif conn.state == "checking":
            conn_line = Text("电表连接: 正在自动检测串口与管理芯表钟应答...", style="bright_yellow")
        else:
            ports_hint = (" | 串口: " + ", ".join(conn.ports[:2])) if conn.ports else ""
            conn_line = Text(f"电表连接: 异常 — {conn.detail}{ports_hint} (按 c 重测)", style="bold red")
        log_mode = Text(
            "日志落盘: 开启（默认产生 .log / .json / .jsonl，按 l 关闭）" if self.save_log else "日志落盘: 关闭（RUNLOG_NO_FILE=1，仅终端输出，按 l 开启）",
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
            Text(""),
            Text(f"预定义步骤 ({len((plan.blueprint or {}).get('steps') or [])}):", style="bold green"),
            Text("  " + " → ".join(s["title"] for s in ((plan.blueprint or {}).get("steps") or [])[:8]), style="bright_white"),
        )
        return left, Panel(body, title="选中测试方案详情（Enter 另开黑窗运行 / a 带参运行）", box=box.ROUNDED, border_style="bright_blue")

    def render(self, console: Console) -> Layout:
        self._clamp_indices()
        height = max(20, console.size.height)
        layout = Layout()
        layout.split_column(Layout(self._render_header(), name="header", size=3), Layout(name="body", ratio=1), Layout(self._render_footer(), name="footer", size=3))
        if self.view == "engines":
            left, right = self._render_engines(height)
            layout["body"].split_row(Layout(left, ratio=45), Layout(right, ratio=55))
        elif self.view == "apps":
            left, right = self._render_apps(height)
            layout["body"].split_row(Layout(left, ratio=45), Layout(right, ratio=55))
        else:
            left, right = self._render_plans(height)
            right_node = right if isinstance(right, Layout) else Layout(right)
            right_node.ratio = 62
            layout["body"].split_row(Layout(left, ratio=38), right_node)
        return layout


def _read_key() -> Optional[str]:
    if msvcrt is None or not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        return {"H": "UP", "P": "DOWN", "I": "PGUP", "Q": "PGDN", "G": "HOME", "O": "END"}.get(msvcrt.getwch())
    return ch


def _ask_extra_args(console: Console, plan: PlanInfo) -> Optional[List[str]]:
    console.clear()
    console.print(Panel(f"[bold bright_green]{plan.title}[/]\n[dim]{plan.rel_path}[/]", title="带参另开黑窗运行", border_style="green"))
    if plan.cli_flags:
        console.print(f"[cyan]可用参数参考：[/]{' '.join(plan.cli_flags)}")
    try:
        raw = input("追加命令行参数（直接回车 = 不追加，输入 :cancel 取消）：").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if raw == ":cancel":
        return None
    return shlex.split(raw, posix=False) if raw else []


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
        console.print(f"[bold green]型号 {m.name}[/] ({m.project_name} | 表号 {m.table_addr}): 黑盒 {len(m.plans_com)} 项 / 白盒 {len(m.plans_wb)} 项 / 实机运维 {len(catalog.ops_plans)} 项")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Arale 全屏 TUI 备用控制台 (start)")
    parser.add_argument("--once", action="store_true", help="单次打印引擎、业务层与方案总览后退出")
    parser.add_argument("--no-log", action="store_true", help="启动时默认关闭测试方案日志落盘（默认开启）")
    args = parser.parse_args(argv)

    console = Console()
    catalog = scan_workspace()
    if args.once:
        return _print_once(console, catalog)

    app = StartApp(catalog, save_log=not args.no_log)
    last_ports = _list_com_devices()
    last_port_poll = time.monotonic()
    app.trigger_conn_check()
    pending_action: Optional[Tuple[str, Optional[PlanInfo]]] = None

    while True:
        last_size = console.size
        last_conn_seq = app.conn_snapshot().seq
        last_run_seq = app.active_run.seq if app.active_run else -1
        last_tick = time.monotonic()
        with Live(app.render(console), console=console, screen=True, auto_refresh=False, transient=True) as live:
            while True:
                need_redraw = False
                key = _read_key()
                while key is not None:
                    low = key.lower() if len(key) == 1 else key
                    if low in ("q", "\x03"):
                        return 0
                    elif low == "1":
                        app.view, need_redraw = "engines", True
                        app.set_status("视图: 底层引擎")
                    elif low == "2":
                        app.view, need_redraw = "apps", True
                        app.set_status("视图: 通用业务层")
                    elif low == "3":
                        app.view, need_redraw = "plans", True
                        app.set_status("视图: 测试方案")
                    elif low in ("UP", "k"):
                        app.move(-1)
                        app.data_scroll = 0
                        need_redraw = True
                    elif low in ("DOWN", "j"):
                        app.move(1)
                        app.data_scroll = 0
                        need_redraw = True
                    elif low == "PGUP":
                        app.move(-8)
                        app.data_scroll = 0
                        need_redraw = True
                    elif low == "PGDN":
                        app.move(8)
                        app.data_scroll = 0
                        need_redraw = True
                    elif low == "r":
                        app.catalog = scan_workspace()
                        app._rebuild_engine_rows()
                        if not app.has_active_run():
                            app.trigger_conn_check()
                        app.set_status(f"已重新扫描 ({app.catalog.scanned_at})")
                        need_redraw = True
                    elif low == "c":
                        if app.has_active_run():
                            app.set_status("当前已有测试占用串口，请先等待或按 x 终止", "bold red")
                        else:
                            app.trigger_conn_check()
                            app.set_status("正在重新检测电表连接...")
                        need_redraw = True
                    elif low == "l":
                        app.save_log = not app.save_log
                        app.set_status("已开启日志落盘（默认）" if app.save_log else "已关闭日志落盘（仅终端显示）")
                        need_redraw = True
                    elif low == "x":
                        app.stop_active_run()
                        need_redraw = True
                    elif low == "g":
                        if app.jump_to_active_run():
                            need_redraw = True
                    elif low == "v" and app.view == "plans":
                        app.right_mode = "detail" if app.right_mode == "monitor" else "monitor"
                        app.set_status("右侧视图: 实时运行看板" if app.right_mode == "monitor" else "右侧视图: 方案静态详情")
                        need_redraw = True
                    elif low == "d" and app.view == "plans":
                        app.data_view_idx = (app.data_view_idx + 1) % len(app.data_views)
                        app.data_scroll = 0
                        app.right_mode = "monitor"
                        app.set_status(f"数据视图: {app.data_views[app.data_view_idx][1]}", "bright_cyan")
                        need_redraw = True
                    elif low == "[" and app.view == "plans":
                        app.data_scroll += 6
                        need_redraw = True
                    elif low == "]" and app.view == "plans":
                        app.data_scroll = max(0, app.data_scroll - 6)
                        need_redraw = True
                    elif low == "0" and app.view == "plans":
                        app.data_scroll = 0
                        need_redraw = True
                    elif low == "e" and app.view == "apps":
                        app.app_filter_idx = (app.app_filter_idx + 1) % len(app.app_filters)
                        app.app_idx = 0
                        app.set_status(f"业务过滤: {app.app_filters[app.app_filter_idx]}")
                        need_redraw = True
                    elif low == "t" and app.view == "plans":
                        app.plan_tab_idx = (app.plan_tab_idx + 1) % len(app.plan_tabs)
                        app.plan_idx = 0
                        app.data_scroll = 0
                        app.set_status(f"方案分组: {app.plan_tabs[app.plan_tab_idx][1]}")
                        need_redraw = True
                    elif low == "m" and app.view == "plans" and app.catalog.models:
                        app.model_idx = (app.model_idx + 1) % len(app.catalog.models)
                        app.plan_idx = 0
                        cur = app.current_model()
                        if not app.has_active_run():
                            app.trigger_conn_check()
                        app.set_status(f"切换型号: {cur.name if cur else '-'}")
                        need_redraw = True
                    elif low == "f" and app.view == "plans":
                        pending_action = ("filter", None)
                        break
                    elif low == "\x1b" and app.view == "plans" and app.plan_filter:
                        app.plan_filter = ""
                        app.plan_idx = 0
                        app.set_status("已清空筛选")
                        need_redraw = True
                    elif low in ("\r", "\n"):
                        if app.view == "engines" and app.engine_rows:
                            eng, _ = app.engine_rows[app.engine_idx]
                            app.view = "apps"
                            app.app_filter_idx = app.app_filters.index(eng) if eng in app.app_filters else 0
                            app.app_idx = 0
                            app.set_status(f"已定位 [{eng}] 下属业务层")
                            need_redraw = True
                        elif app.view == "plans":
                            plans = app.visible_plans()
                            if plans:
                                app.start_plan(plans[app.plan_idx])
                                need_redraw = True
                    elif low == "a" and app.view == "plans":
                        plans = app.visible_plans()
                        if plans:
                            if app.has_active_run():
                                app.set_status("当前已有测试占用串口，请先等待或按 x 终止", "bold red")
                                need_redraw = True
                            else:
                                pending_action = ("run_args", plans[app.plan_idx])
                                break
                    key = _read_key()

                if pending_action is not None:
                    break
                if app.poll_active_run():
                    need_redraw = True
                now_m = time.monotonic()
                if not app.has_active_run() and now_m - last_port_poll >= 2.0:
                    last_port_poll = now_m
                    cur_ports = _list_com_devices()
                    if cur_ports != last_ports:
                        last_ports = cur_ports
                        app.trigger_conn_check()
                        app.set_status("检测到串口热插拔变动，正在自动重测连接...")
                        need_redraw = True
                cur_run_seq = app.active_run.seq if app.active_run else -1
                if cur_run_seq != last_run_seq:
                    last_run_seq = cur_run_seq
                    need_redraw = True
                elif app.has_active_run() and now_m - last_tick >= 0.5:
                    last_tick = now_m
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
            app.set_status(f"筛选: '{kw}'" if kw else "已清空筛选")
        elif action == "run_args" and target is not None:
            extra = _ask_extra_args(console, target)
            if extra is not None:
                app.start_plan(target, extra_args=extra)
            else:
                app.set_status("已取消带参启动")


if __name__ == "__main__":
    raise SystemExit(main())
