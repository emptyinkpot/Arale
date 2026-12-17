#!/usr/bin/env python3
"""Arale 本地 GUI 桌面控制台服务（纯标准库 HTTP + SSE，零新增依赖）。"""
from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse
import webbrowser

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ui.core import AraleController, list_plan_logs
from ui.meter_sim import VirtualMeterLab, dissect_raw_hex

INDEX_HTML = Path(__file__).resolve().parent / "index.html"


def _find_app_browser() -> Optional[str]:
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _open_gui_window(url: str, *, force_browser: bool = False) -> str:
    if not force_browser and os.name == "nt":
        exe = _find_app_browser()
        if exe:
            try:
                subprocess.Popen(
                    [exe, f"--app={url}", "--window-size=1440,900"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return f"app:{Path(exe).name}"
            except Exception:
                pass
    webbrowser.open(url)
    return "browser"


class GuiHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler_cls, controller: AraleController, auto_exit: bool):
        super().__init__(addr, handler_cls)
        self.controller = controller
        self.sim = VirtualMeterLab()
        self.auto_exit = auto_exit
        self.ever_connected = False
        self.last_heartbeat = time.monotonic()
        self.closing_at: Optional[float] = None
        self._hb_lock = threading.Lock()

    def touch_client(self) -> None:
        with self._hb_lock:
            self.ever_connected = True
            self.last_heartbeat = time.monotonic()
            self.closing_at = None

    def mark_closing(self) -> None:
        with self._hb_lock:
            self.closing_at = time.monotonic()

    def should_exit(self) -> bool:
        if not self.auto_exit or self.controller.has_active_run():
            return False
        now = time.monotonic()
        with self._hb_lock:
            if not self.ever_connected:
                return False
            if self.closing_at is not None and now - self.closing_at >= 3.0 and now - self.last_heartbeat >= 2.5:
                return True
            return now - self.last_heartbeat >= 14.0


class AraleGuiHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return None

    def _send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(raw, "application/json; charset=utf-8", status=status)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 2 * 1024 * 1024))
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def do_GET(self) -> None:
        srv: GuiHTTPServer = self.server  # type: ignore[assignment]
        ctrl = srv.controller
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            srv.touch_client()
            if not INDEX_HTML.is_file():
                self._send_bytes(b"index.html missing", "text/plain; charset=utf-8", 404)
                return
            self._send_bytes(INDEX_HTML.read_bytes(), "text/html; charset=utf-8")
            return

        if path == "/api/state":
            srv.touch_client()
            self._send_json(ctrl.state_dict())
            return

        if path == "/api/sim/state":
            srv.touch_client()
            self._send_json(srv.sim.state_dict())
            return

        if path == "/api/session":
            srv.touch_client()
            rel = (qs.get("rel") or [None])[0]
            sess = ctrl.session_dict(rel)
            self._send_json({"session": sess})
            return

        if path == "/api/logs":
            srv.touch_client()
            rel = (qs.get("rel") or [""])[0]
            plan = ctrl.find_plan(rel)
            if plan is None:
                self._send_json({"error": "未找到方案"}, status=404)
                return
            self._send_json({"logs": list_plan_logs(plan)})
            return

        if path == "/api/log-file":
            srv.touch_client()
            rel = (qs.get("path") or [""])[0]
            if not rel:
                self._send_json({"error": "缺少 path 参数"}, status=400)
                return
            try:
                target = (ROOT / rel).resolve()
                target.relative_to(ROOT.resolve())
            except Exception:
                self._send_json({"error": "非法路径"}, status=403)
                return
            if not target.is_file() or target.suffix.lower() not in (".log", ".json", ".html"):
                self._send_json({"error": "文件不存在或不支持的类型"}, status=404)
                return
            if target.suffix.lower() == ".html":
                self._send_bytes(target.read_bytes(), "text/html; charset=utf-8")
                return
            size = target.stat().st_size
            max_bytes = 400 * 1024
            with target.open("rb") as fh:
                if size > max_bytes:
                    fh.seek(size - max_bytes)
                    content = f"... (文件共 {size // 1024} KB，仅展示末尾 {max_bytes // 1024} KB) ...\n" + fh.read().decode("utf-8", errors="replace")
                else:
                    content = fh.read().decode("utf-8", errors="replace")
            self._send_json({"name": target.name, "rel_path": rel, "size": size, "content": content})
            return

        if path == "/api/events":
            srv.touch_client()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            ver = -1
            last_push = 0.0
            try:
                while not ctrl._stop_evt.is_set():
                    cur = ctrl.wait_for_change(ver, timeout=0.6)
                    now = time.monotonic()
                    if cur != ver or (ctrl.has_active_run() and now - last_push >= 0.5):
                        ver = cur
                        last_push = now
                        payload = {
                            "state": ctrl.state_dict(),
                            "active_session": ctrl.session_dict(None),
                        }
                        chunk = f"event: update\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    elif now - last_push >= 5.0:
                        last_push = now
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return
            return

        self._send_json({"error": "Not Found"}, status=404)

    def do_POST(self) -> None:
        srv: GuiHTTPServer = self.server  # type: ignore[assignment]
        ctrl = srv.controller
        path = urlparse(self.path).path
        body = self._read_json()

        if path == "/api/heartbeat":
            srv.touch_client()
            self._send_json({"ok": True})
            return

        if path == "/api/closing":
            srv.mark_closing()
            self._send_json({"ok": True})
            return

        srv.touch_client()

        if path == "/api/run":
            rel = str(body.get("rel_path") or "")
            args_list: List[str] = [str(x) for x in (body.get("args") or []) if str(x)]
            extra_raw = str(body.get("extra_raw") or "").strip()
            if extra_raw:
                try:
                    args_list.extend(shlex.split(extra_raw, posix=False))
                except ValueError as exc:
                    self._send_json({"ok": False, "error": f"附加参数格式错误: {exc}"}, status=400)
                    return
            save_log = body.get("save_log")
            open_console = bool(body.get("open_console", False))
            ok, msg, sess = ctrl.start_plan(rel, extra_args=args_list, save_log=save_log, open_console=open_console)
            self._send_json({"ok": ok, "message": msg, "session": sess}, status=200 if ok else 409)
            return

        if path == "/api/stop":
            ok, msg = ctrl.stop_active()
            self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
            return

        if path == "/api/batch/start":
            raw_items = body.get("items") or []
            parsed_items: List[Dict[str, Any]] = []
            for it in raw_items:
                if not isinstance(it, dict):
                    continue
                al: List[str] = [str(x) for x in (it.get("args") or []) if str(x)]
                er = str(it.get("extra_raw") or "").strip()
                if er:
                    try:
                        al.extend(shlex.split(er, posix=False))
                    except ValueError as exc:
                        self._send_json({"ok": False, "error": f"附加参数格式错误: {exc}"}, status=400)
                        return
                parsed_items.append({"rel_path": str(it.get("rel_path") or ""), "args": al})
            ok, msg, bstate = ctrl.start_batch(
                parsed_items,
                loops=int(body.get("loops", 1) or 1),
                interval_sec=float(body.get("interval_sec", 2.0) or 0.0),
                stop_on_fail=bool(body.get("stop_on_fail", False)),
                save_log=body.get("save_log"),
                open_console=bool(body.get("open_console", False)),
            )
            self._send_json({"ok": ok, "message": msg, "batch": bstate}, status=200 if ok else 409)
            return

        if path == "/api/verdicts/clear":
            ctrl.clear_verdicts()
            self._send_json({"ok": True, "message": "已清空整表结论汇总"})
            return

        if path == "/api/probe":
            ok = ctrl.trigger_conn_check()
            if not ok:
                self._send_json({"ok": False, "message": "当前已有测试占用串口，请先等待或终止当前测试"}, status=409)
                return
            self._send_json({"ok": True, "message": "正在重新检测电表连接..."})
            return

        if path == "/api/discover":
            ok = ctrl.trigger_cap_probe()
            if not ok:
                self._send_json({"ok": False, "message": "未连通电表或当前串口占用中"}, status=409)
                return
            self._send_json({"ok": True, "message": "正在后台只读探明实表能力..."})
            return

        if path.startswith("/api/sim/"):
            try:
                if path == "/api/sim/reset":
                    pid = body.get("proto_id")
                    self._send_json({"ok": True, "state": srv.sim.reset(str(pid) if pid else None)})
                    return
                if path == "/api/sim/env":
                    res = srv.sim.update_env(body)
                    self._send_json({"ok": True, **res})
                    return
                if path == "/api/sim/step-loop":
                    self._send_json({"ok": True, "state": srv.sim.step_loop()})
                    return
                if path == "/api/sim/send":
                    cmd_id = str(body.get("cmd_id") or "get_energy")
                    channel = str(body.get("channel") or "CH485")
                    custom_oad = str(body.get("custom_oad") or "")
                    custom_op = str(body.get("custom_op") or "GET")
                    res = srv.sim.send_command(cmd_id, channel=channel, custom_oad=custom_oad, custom_op=custom_op)
                    self._send_json({"ok": True, **res})
                    return
                if path == "/api/sim/dissect":
                    raw_hex = str(body.get("hex") or "")
                    res = dissect_raw_hex(raw_hex)
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return
                if path == "/api/sim/scenario":
                    sid = str(body.get("scenario_id") or "")
                    step_idx = int(body.get("step_index", 0))
                    res = srv.sim.run_scenario_step(sid, step_idx)
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return
            except Exception as exc:
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=500)
                return

        if path == "/api/rescan":
            ctrl.rescan()
            self._send_json({"ok": True, "state": ctrl.state_dict()})
            return

        if path == "/api/settings":
            if "save_log" in body:
                ctrl.set_save_log(bool(body["save_log"]))
            if "active_model" in body:
                ctrl.set_model(str(body["active_model"]))
            self._send_json({"ok": True, "state": ctrl.state_dict()})
            return

        self._send_json({"error": "Not Found"}, status=404)


def run_gui(
    *,
    port: int = 0,
    save_log: bool = True,
    open_window: bool = True,
    force_browser: bool = False,
    auto_exit: bool = True,
) -> int:
    ctrl = AraleController(save_log=save_log)
    server = GuiHTTPServer(("127.0.0.1", port), AraleGuiHandler, ctrl, auto_exit=auto_exit)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"

    if auto_exit:
        def watchdog() -> None:
            while not ctrl._stop_evt.is_set():
                time.sleep(1.0)
                if server.should_exit():
                    ctrl.shutdown()
                    server.shutdown()
                    break

        threading.Thread(target=watchdog, daemon=True).start()

    if open_window:
        mode = _open_gui_window(url, force_browser=force_browser)
        print(f"[Arale GUI] 已启动 ({mode}): {url}", flush=True)
    else:
        print(f"[Arale GUI] 服务已就绪: {url}", flush=True)

    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        ctrl.shutdown()
        server.server_close()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Arale 桌面 GUI 控制台")
    parser.add_argument("--port", type=int, default=0, help="监听端口（默认自动分配空闲端口）")
    parser.add_argument("--no-log", action="store_true", help="启动时默认关闭测试方案日志落盘")
    parser.add_argument("--browser", action="store_true", help="强制在默认浏览器标签页打开")
    parser.add_argument("--no-open", action="store_true", help="仅启动服务不自动打开窗口")
    parser.add_argument("--no-auto-exit", action="store_true", help="关闭页面后保持后端常驻不自动退出")
    args = parser.parse_args(argv)
    return run_gui(
        port=args.port,
        save_log=not args.no_log,
        open_window=not args.no_open,
        force_browser=args.browser,
        auto_exit=not args.no_auto_exit and not args.no_open,
    )


if __name__ == "__main__":
    raise SystemExit(main())
