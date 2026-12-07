# -*- coding: utf-8 -*-
"""串口传输与选口：枚举、线路参数、原始字节收发和关闭。698 目标探活由 meterlib.session 注册。"""
import os
import time
import importlib
import uuid
import multiprocessing

from common import runlog


__all__ = ["PortselError", "list_ports", "candidates", "describe", "pick",
           "RawCom", "exchange_bytes", "write_bytes", "read_bytes", "open_com", "set_probe", "probe_installed",
           "serial_settings", "set_baudrate", "log_context", "DEFAULT_BAUD", "DEFAULT_BYTESIZE",
           "DEFAULT_PARITY", "DEFAULT_STOPBITS"]

DEFAULT_BAUD = 9600  # 库默认波特率，调用方可以覆盖。
DEFAULT_BYTESIZE = 8  # 默认数据位。
DEFAULT_PARITY = "E"  # 默认偶校验。
DEFAULT_STOPBITS = 1  # 默认停止位。

# match 里认得的键。多写一个键 = 拼错一个键而**静默不筛**, 故这里点名校验(见 candidates)。
_KEYS = ("vid", "pid", "serial", "desc")


class PortselError(RuntimeError):
    """枚举不可用 / 判据不命中 / 候选含糊时抛这个, 带人话解释。"""


# =====================================================================================
# 一、选口 —— 枚举
# =====================================================================================
def list_ports():
    """系统当前认得的所有串口 → pyserial 的 ListPortInfo 列表。

    枚举**本身**不可用(没装 pyserial / 底层报错) 才抛 —— 「一个口都没有」是 `[]`, 不是错误。
    """
    try:
        import serial.tools.list_ports
    except Exception as exc:                      # pragma: no cover - 环境问题
        raise PortselError(
            "没装 pyserial(枚举串口要用它)。装法:\n"
            "    pip install pyserial -i https://pypi.tuna.tsinghua.edu.cn/simple\n"
            "(原错误: %s)" % exc)
    try:
        return list(serial.tools.list_ports.comports())
    except Exception as exc:
        raise PortselError("串口枚举失败: %s" % exc)


def _one(p):
    """pyserial 的 ListPortInfo → 本模块的字典形状(字段缺失一律 None, 不缺就缺得明白)。"""
    return {"device": getattr(p, "device", None),
            "desc": getattr(p, "description", None) or "",
            "vid": getattr(p, "vid", None),
            "pid": getattr(p, "pid", None),
            "serial": getattr(p, "serial_number", None),
            "hwid": getattr(p, "hwid", None) or ""}


def _hit(c, match):
    """单个候选过判据? —— 填了的字段必须全中。`serial` 单独处理: 大小写/前后空白不算差异。"""
    if match.get("vid") is not None and c["vid"] != match["vid"]:
        return False
    if match.get("pid") is not None and c["pid"] != match["pid"]:
        return False
    if match.get("serial") is not None:
        want = str(match["serial"]).strip().upper()
        got = (c["serial"] or "").strip().upper()
        if got != want:
            return False
    if match.get("desc") is not None:
        if str(match["desc"]).lower() not in (c["desc"] or "").lower():
            return False
    return True


def candidates(match, ports=None):
    """按判据筛 → `[{"device","desc","vid","pid","serial","hwid"}, …]`(按口名排序)。

    `ports` = 注入用(自检喂假口表, 不碰真系统); None ⇒ 现枚举。
    候选为空 = 合法(桥没插), **不抛** —— 抛不抛是调用方的分寸(见模块头)。
    """
    bad = [k for k in (match or {}) if k not in _KEYS]
    if bad:
        # 拼错的键**必须响** : 静默不筛 = 把判据写松了而没人知道。
        raise PortselError("判据里有不认识的键 %s(只认 %s)" % (bad, list(_KEYS)))
    raw = list_ports() if ports is None else list(ports)
    hits = [_one(p) for p in raw]
    hits = [c for c in hits if _hit(c, match or {})]
    hits.sort(key=lambda c: (c["device"] or ""))
    return hits


def describe(match):
    """判据 → 一句人话(报错与体检里用)。空判据明说"不筛", 别让人以为筛过了。"""
    if not match:
        return "(空判据 —— 任何串口都算候选)"
    bits = []
    for k in _KEYS:
        v = (match or {}).get(k)
        if v is None:
            continue
        bits.append("%s=%s" % (k, ("0x%04X" % v) if k in ("vid", "pid") else v))
    return " ".join(bits) if bits else "(判据全为 None —— 等于不筛)"


def pick(match, ports=None):
    """判据 → **恰好一个**候选的口名; 0 个 / 多个都抛。

    给"不做握手也要拿个口"的场合(体检报告、应急)。带握手的那条路(open_com)不用它 ——
    它要拿**候选列表**逐个证明, 见模块头。
    """
    hits = candidates(match, ports=ports)
    if len(hits) == 1:
        return hits[0]["device"]
    got = " ".join(c["device"] or "?" for c in hits) or "(无)"
    if not hits:
        raise PortselError(
            "没有串口满足判据 [%s]。检查: ①USB-485 桥插好没有; ②驱动装了没有"
            "(设备管理器里有没有 'Silicon Labs CP210x'); ③判据是不是写窄了。" % describe(match))
    raise PortselError(
        "有 %d 个串口都满足判据 [%s]: %s\n"
        "→ 把判据写窄(加 serial=)再跑 —— **不替你猜**。" % (len(hits), describe(match), got))


# =====================================================================================
# 二、传输 —— 一个串口对象要提供的五个动作
# =====================================================================================
# 任何通道对象只要实现这五个动作, 本模块就当串口用:
#     in_waiting            已到达但未读取的字节数
#     write(b)              发字节, 返回发出几个
#     flush()               等发完
#     read(n)               读至多 n 字节(可以立刻返回空 —— 由调用方轮询)
#     close()               关
# 协议层(698 / 645)只认这五个, 不认"串口"这个名字。加 IIC / SPI 就是照它实现一个新类。
_HANDSHAKE_TIMEOUT = 2.0  # 默认目标探活预算，单位秒。


def _serial_kw(baud=DEFAULT_BAUD, *, bytesize=DEFAULT_BYTESIZE,
               parity=DEFAULT_PARITY, stopbits=DEFAULT_STOPBITS):
    import serial
    if type(baud) is not int or baud <= 0:
        raise ValueError('波特率使用正整数bps')
    if type(bytesize) is not int or bytesize not in serial.SerialBase.BYTESIZES:
        raise ValueError('数据位应为5、6、7或8')
    if not isinstance(parity, str) or parity.upper() not in serial.SerialBase.PARITIES:
        raise ValueError('校验应为N、E、O、M或S')
    if type(stopbits) not in (int, float) or stopbits not in serial.SerialBase.STOPBITS:
        raise ValueError('停止位应为1、1.5或2')
    return dict(baudrate=baud, bytesize=bytesize, parity=parity.upper(),
                stopbits=stopbits, timeout=0.05, write_timeout=2)


class RawCom:  # Windows同步COM通道；DCB和常量复用pySerial的Win32声明。
    _PURGE = 0x000A  # PURGE_RXABORT | PURGE_RXCLEAR

    def __init__(self, port, baud=DEFAULT_BAUD, *, bytesize=DEFAULT_BYTESIZE,
                 parity=DEFAULT_PARITY, stopbits=DEFAULT_STOPBITS):
        import ctypes
        settings = _serial_kw(baud, bytesize=bytesize, parity=parity, stopbits=stopbits)
        if os.name != "nt":
            raise OSError("RawCom仅在Windows可用")
        from serial import win32 as w
        self._ct, self._w = ctypes, w
        self._flush = ctypes.WinDLL('kernel32', use_last_error=True).FlushFileBuffers
        self._flush.argtypes, self._flush.restype = [ctypes.c_void_p], ctypes.c_int
        self.port, self.raw_com = port, True
        self._closed = True
        self.h = w.CreateFile("\\\\.\\" + port, w.GENERIC_READ | w.GENERIC_WRITE,
                              0, None, w.OPEN_EXISTING, 0, None)
        if self.h in (None, 0, w.INVALID_HANDLE_VALUE):
            raise ctypes.WinError()
        self._closed = False
        try:
            dcb = w.DCB()
            dcb.DCBlength = ctypes.sizeof(dcb)
            if not w.GetCommState(self.h, ctypes.byref(dcb)):
                raise ctypes.WinError()
            dcb.BaudRate, dcb.ByteSize = settings['baudrate'], settings['bytesize']
            dcb.Parity = {'N': w.NOPARITY, 'E': w.EVENPARITY, 'O': w.ODDPARITY,
                          'M': w.MARKPARITY, 'S': w.SPACEPARITY}[settings['parity']]
            dcb.StopBits = {1: w.ONESTOPBIT, 1.5: w.ONE5STOPBITS, 2: w.TWOSTOPBITS}[stopbits]
            dcb.fBinary, dcb.fParity = 1, int(settings['parity'] != 'N')
            dcb.fOutxCtsFlow = dcb.fOutxDsrFlow = dcb.fDsrSensitivity = 0
            dcb.fOutX = dcb.fInX = dcb.fNull = dcb.fErrorChar = dcb.fAbortOnError = 0
            dcb.fDtrControl, dcb.fRtsControl = w.DTR_CONTROL_ENABLE, w.RTS_CONTROL_ENABLE
            if not w.SetCommState(self.h, ctypes.byref(dcb)):
                raise ctypes.WinError()
            actual = w.DCB()
            actual.DCBlength = ctypes.sizeof(actual)
            if not w.GetCommState(self.h, ctypes.byref(actual)):
                raise ctypes.WinError()
            if (actual.BaudRate, actual.ByteSize, actual.Parity, actual.StopBits, actual.fParity) != (
                    dcb.BaudRate, dcb.ByteSize, dcb.Parity, dcb.StopBits, dcb.fParity):
                raise OSError('RawCom线路参数回读与请求不符')
            timeouts = w.COMMTIMEOUTS()
            timeouts.ReadIntervalTimeout = w.MAXDWORD  # 非阻塞读取，由事务层管理收包预算。
            timeouts.WriteTotalTimeoutConstant = int(settings['write_timeout'] * 1000)
            if not w.SetCommTimeouts(self.h, ctypes.byref(timeouts)):
                raise ctypes.WinError()
            self.baudrate, self.bytesize = actual.BaudRate, actual.ByteSize
            self.parity, self.stopbits = settings['parity'], settings['stopbits']
        except BaseException as error:
            try:
                self.close()
            except Exception as close_error:
                error.add_note('RawCom关闭失败: %s' % close_error)
            raise

    @property
    def is_open(self):
        return not self._closed

    def _require_open(self):
        if self._closed:
            raise OSError('RawCom串口已关闭')

    @property
    def in_waiting(self):
        self._require_open()
        errors, stat = self._w.DWORD(), self._w.COMSTAT()
        if not self._w.ClearCommError(self.h, self._ct.byref(errors), self._ct.byref(stat)):
            raise self._ct.WinError()
        return stat.cbInQue

    def read(self, n=1):
        self._require_open()
        if type(n) is not int or n < 0:
            raise ValueError('读取长度使用非负整数')
        if not n:
            return b''
        buf, got = (self._ct.c_ubyte * n)(), self._w.DWORD()
        if not self._w.ReadFile(self.h, buf, n, self._ct.byref(got), None):
            raise self._ct.WinError()
        return bytes(buf[:got.value])

    def write(self, b):
        self._require_open()
        data = bytes(b)
        buf = (self._ct.c_ubyte * len(data)).from_buffer_copy(data)
        got = self._w.DWORD()
        if not self._w.WriteFile(self.h, buf, len(data), self._ct.byref(got), None):
            raise self._ct.WinError()
        return got.value

    def flush(self):
        self._require_open()
        if not self._flush(self.h):
            raise self._ct.WinError()

    def reset_input_buffer(self):
        self._require_open()
        if not self._w.PurgeComm(self.h, self._PURGE):
            raise self._ct.WinError()

    def close(self):
        if not self._closed:
            self._closed = True
            if not self._w.CloseHandle(self.h):
                raise self._ct.WinError()


def serial_settings(ser):
    """读取pySerial线路参数；RawCom/BLE不提供串口参数配置能力。"""
    if ser is None:
        raise RuntimeError('串口尚未打开')
    if getattr(ser, 'raw_com', False) or getattr(ser, 'transport_kind', None) == 'ble':
        raise TypeError('该传输不支持配置串口线路参数')
    if not callable(getattr(ser, 'get_settings', None)) or not callable(getattr(ser, 'apply_settings', None)):
        raise TypeError('串口变速需要pySerial的get_settings/apply_settings接口')
    if not getattr(ser, 'is_open', False):
        raise RuntimeError('串口尚未打开')
    return dict(ser.get_settings())


def set_baudrate(ser, baudrate):
    """排空发送队列后仅改变本地波特率，保留接收数据并返回前后参数及时间。"""
    if type(baudrate) is not int or baudrate <= 0:
        raise ValueError('本地波特率使用正整数bps')
    before = serial_settings(ser)
    started = time.monotonic()
    try:
        ser.flush()
        ser.apply_settings({'baudrate': baudrate})
        after = serial_settings(ser)
        expected = dict(before, baudrate=baudrate)
        if after != expected:
            raise OSError(f'串口变速后的参数与请求不符: {after!r}')
    except Exception as exc:
        change = dict(before=before, requested_baudrate=baudrate, started=started,
                      completed=time.monotonic(), after=None)
        try:
            change['after'] = serial_settings(ser)
        except Exception:
            pass
        exc.serial_change = change
        raise
    change = dict(before=before, after=after, requested_baudrate=baudrate,
                  started=started, completed=time.monotonic())
    return change


def log_context(ser, *, transaction_id=None, **fields):
    """记录实际传输对象和端口；串口接线用途由脚本单独描述。"""
    return dict(transport=getattr(ser, 'transport_kind', 'serial'),
                port=getattr(ser, 'port', None), transaction_id=transaction_id, **fields)


def exchange_bytes(ser, frame, wait=2.0, tag="", peer="", what="", quiet=False):
    """写入字节并收应答，至接收静默0.15s或超时；保留FE前导。

    quiet仅控制控制台帧播报，JSONL仍记录尝试、写入完成、异常和超时。
    每次收发使用独立transaction_id，记录传输方式、端口、协议和调用方标签。
    serial.tx仅证明底层write及flush完成；写异常的written为已知写入字节数。
    """
    if wait <= 0:
        raise ValueError('收发超时必须大于0')
    started = time.monotonic()
    deadline = started + wait
    proto = runlog.proto_of(frame)
    context = log_context(ser, transaction_id=uuid.uuid4().hex,
                          protocol=proto, tag=tag, peer=peer, operation=what)
    wire = dict(n=len(frame), hex=frame.hex(" ").upper())
    runlog.emit('serial.tx.attempt', **context, **wire, channel='A')
    try:
        write_bytes(ser, frame, deadline=deadline)
    except Exception as exc:
        runlog.emit('serial.tx.error', **context, **wire,
                    written=getattr(exc, 'bytes_written', 0),
                    error=dict(type=type(exc).__name__, message=str(exc)), channel='A')
        raise
    runlog.emit('serial.tx', **context, **wire, state='written',
                display=None if quiet else {'kind': 'frame', 'direction': '发',
                'frame': frame, 'protocol': proto, 'peer': peer, 'what': what}, channel='A')
    buf = bytearray()
    last_rx = None
    try:
        while time.monotonic() < deadline:
            n = read_bytes(ser, 256)
            if n:
                buf += n
                last_rx = time.monotonic()
            elif last_rx is not None and time.monotonic() - last_rx >= 0.15:
                break
            time.sleep(min(0.02, max(0, deadline - time.monotonic())))
    except Exception as exc:
        runlog.emit('serial.rx.error', **context, n=len(buf), hex=buf.hex(' ').upper() or None,
                    error=dict(type=type(exc).__name__, message=str(exc)), channel='A')
        raise
    # 收不到时 `hex=None`, **不是** `"(无应答)"` —— 这一路是给机器读的, `None` 才是可判的:
    # 读方 `r["hex"] is None` 一句话就分得出"表压根没应"与"应了、内容恰好是这个字符串"。
    # `waited` = **实际**等了多久(不是 `wait=` 那个上限) —— 「这一帧为什么慢」只有它答得了;
    # 使用单调时钟记录整笔收发耗时，避免系统校时影响超时预算。
    runlog.emit("serial.rx", **context, n=len(buf), hex=buf.hex(" ").upper() or None,
                unit='exchange', waited=round(time.monotonic() - started, 3),
                display=None if quiet else {'kind': 'frame', 'direction': '收',
                'frame': bytes(buf), 'protocol': proto, 'peer': peer, 'what': what}, channel='A')
    if runlog.enabled():
        if not buf:
            runlog.emit('serial.rx.timeout', **context, n=0, hex=None,
                        waited=round(time.monotonic() - started, 3), channel='A')
    return bytes(buf)




# =====================================================================================
# 三、探活 —— "口后面是不是那块表"(由**协议层**装进来, 不是本模块自己带的)
# =====================================================================================
# 本模块不知道 698/645, 也不该知道。但"筛出来的候选口到底哪个后面是本表"**必须发一帧去问**,
# 而"发什么帧"是协议知识。所以这里只留一个**装配点**(与 swdbg/resolve 的 configure 同一套做法):
#
#     meterlib/session.py 注册公开读钟探活。
#
# ⚠ 没装探针时 `open_com()` **不许静默放过** —— 那会把"确定错"换成"看着一样错"(本仓反复
#   治理的那类静默错误)。它抛, 并说清"该 import 谁"。
_PROBE = None
_PROBE_WHERE = ""


def set_probe(fn, where=""):
    """注册目标探活函数。meterlib.session 提供默认698读钟探活。"""
    global _PROBE, _PROBE_WHERE
    if fn is not None and _PROBE is not None and fn is not _PROBE:
        raise PortselError(
            "探活函数已经被 %s 装过了, 现在又想装 %s —— 两份配方 = 分叉的开始。"
            % (_PROBE_WHERE or "(未记名)", where or "(未记名)"))
    _PROBE = fn
    _PROBE_WHERE = where


def probe_installed():
    """探活装上了没有(自检与体检报告用)。"""
    return _PROBE is not None


def _probe_missing_msg():
    """没装探针时要说的话(单独一句, 好让自检能验它、不必真去装一个探针)。"""
    return (
        "还没有探活函数 —— 「口后面是不是本表」要靠发一帧去问, 那是协议层的事。\n"
        "  → 在脚本里 `from meterlib.session import Session`(注册协议探活), 或用 `probe=False`。")


def _require_probe():
    if _PROBE is None:
        importlib.import_module('meterlib.session')  # 协议探活按需注册。
    if _PROBE is None:
        raise PortselError(_probe_missing_msg())
    return _PROBE


# =====================================================================================
# 三之二、实测凭据 —— 这一次开出来的口, 是不是**当场问过表、表也答了**
# =====================================================================================
# 「这一轮是不是跑在真表上」原先只有一句自述(`application.execution._serial_note` 的"真串口"),
# 而那句话是**字**, 谁都能写。这里把它换成**当场从设备上读出来的东西**:
#   · 桥的 VID:PID 与 USB 序列号 —— 从 `list_ports()` 现查, 桥不在位上查不到;
#   · 探活那一帧的应答 —— `Session.read` 是**单播到本表地址**的读钟帧,
#     答了才说明口后面是本表, 而且**答出来的表钟是从表上现读的时间串**(随时间变)。
# 凭据由 `open_com` 登记, 读侧只认这一份(见 `live_proof`)。谁也别在别处重算一遍 ——
# 重算就是第二份判据, 而"两条通路各判各的"正是本仓反复治理的那类分叉。
_LIVE = {}


def live_proof():
    """最近一次开串口时的实测凭据(进程内单点) → dict 或 None(这一轮压根没开过口)。

    形状: `{"port": "COM3", "bridge": {"vidpid": "10C4:EA60", "sn": "...", "desc": "..."},
            "probe": True, "probe_note": "应了, 表钟=2026-09-22 10:33:05", "when": "..."}`
    `probe=False` ⇒ 口开着, 但**表答没答不知道** —— 拿这种凭据去当"实测"就是把
    "桥插着"当成"表在", 正是本仓不认的那一步。"""
    return dict(_LIVE) if _LIVE else None


def _bridge_fingerprint(device):
    """`device` 那条口的桥指纹, 从**当场枚举到的**设备树取; 取不到就是 None(不编)。"""
    try:
        for p in list_ports():
            if p.device == device:
                vid, pid = getattr(p, "vid", None), getattr(p, "pid", None)
                return {"vidpid": ("%04X:%04X" % (vid, pid)) if vid and pid else None,
                        "sn": getattr(p, "serial_number", None),
                        "desc": getattr(p, "description", None) or ""}
    except Exception as exc:
        return {"vidpid": None, "sn": None, "desc": "查不到: %s" % exc}
    return {"vidpid": None, "sn": None, "desc": "枚举里没有这条口"}


def _record_proof(device, ok, why):
    """登记这一次的凭据(唯一写入口)。`ok` = 探活那一帧**表答了没有**。"""
    _LIVE.clear()
    _LIVE.update({"port": device, "bridge": _bridge_fingerprint(device),
                  "probe": bool(ok), "probe_note": why or "",
                  "when": time.strftime("%Y-%m-%d %H:%M:%S")})


def proof_line():
    """凭据 → 日志头那一行(没有凭据就返回 None, **不编**)。

    字形只在这里出一次: 写侧(`application.execution._serial_note`)、读侧(`runlog.real_run_of`)认的是同一串字。"""
    p = live_proof()
    if not p:
        return None
    b = p["bridge"]
    return ("桥 %s SN=%s | 探活: %s"
            % (b["vidpid"] or "?", b["sn"] or "?",
               p["probe_note"] or ("应了" if p["probe"] else "**没应答**")))


def _open_port(device, settings, raw):
    import serial
    if raw:
        return RawCom(device, settings['baudrate'], bytesize=settings['bytesize'],
                      parity=settings['parity'], stopbits=settings['stopbits'])
    try:
        return serial.Serial(device, **settings)
    except serial.SerialException as error:
        if os.name != 'nt':
            raise
        try:
            return RawCom(device, settings['baudrate'], bytesize=settings['bytesize'],
                          parity=settings['parity'], stopbits=settings['stopbits'])
        except Exception as fallback_error:
            raise fallback_error from error


def _ensure_worker_pythonpath():
    src_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    root_dir = os.path.dirname(src_dir)
    existing = [p for p in os.environ.get('PYTHONPATH', '').split(os.pathsep) if p]
    wanted = [p for p in (root_dir, src_dir) if p not in existing]
    if wanted:
        os.environ['PYTHONPATH'] = os.pathsep.join(wanted + existing)


def _probe_worker(connection, device, probe_fn, settings, raw):
    """在独立进程完成打开、读钟和关闭，允许终止阻塞的驱动调用。"""
    ser = None
    try:
        ser = _open_port(device, settings, raw)
        result = probe_fn(ser)
    except Exception as exc:
        result = False, '%s: %s' % (type(exc).__name__, exc)
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception as exc:
                result = False, '关闭探活串口失败: %s' % exc
            time.sleep(0.2)  # Windows关闭后稍候再重开同一端口。
    connection.send(result)
    connection.close()


def _probe_port(device, probe_fn, settings, raw=False):
    _ensure_worker_pythonpath()  # 确保 spawn 子进程能找到当前仓的 src 与 project
    context = multiprocessing.get_context('spawn')
    receiver, sender = context.Pipe(duplex=False)
    worker = context.Process(target=_probe_worker,
                             args=(sender, device, probe_fn, settings, raw))
    started = time.monotonic()
    worker.start()
    sender.close()
    budget = _HANDSHAKE_TIMEOUT + 3.0  # 预留 Windows spawn 进程启动开销
    try:
        if receiver.poll(max(0, budget - (time.monotonic() - started))):
            try:
                return receiver.recv()
            except EOFError:
                return False, '探测进程退出，未返回结果(exit=%s)' % worker.exitcode
        return False, '完整串口探测超过%.1f秒（打开、通信或关闭未完成）' % budget
    finally:
        receiver.close()
        if worker.is_alive():
            worker.terminate()
        worker.join(timeout=0.2)
        if worker.exitcode is not None:
            worker.close()


def _resolve_com(match, probe, settings, raw):
    hits = candidates(match)
    if not hits:
        msg = '自动识别串口失败: 没有口满足判据 [%s]' % describe(match)
        runlog.record('SERIAL-PORT', subsystem='serial', text=msg,
                        snapshot={'判据': describe(match), '候选': []})
        raise PortselError(msg)
    if not probe:
        # 黑盒脚本的 Meter(..., probe=False) 不做握手；当前机器同时有
        # CP210x USB 口和蓝牙虚拟口时，优先选择 CP210x。
        usb_hits = [h for h in hits
                    if h.get('vid') == 0x10C4 and h.get('pid') == 0xEA60]
        if len(usb_hits) == 1:
            hit = usb_hits[0]
            return hit['device'], False, '按 CP210x USB VID:PID 自动选择，没做探活(probe=False)'
        if len(hits) != 1:
            raise PortselError('关闭探活时需要唯一候选，实际为: %s' %
                               ' '.join(h['device'] for h in hits))
        return hits[0]['device'], False, '没做探活(probe=False)'
    probe_fn = _require_probe()
    runlog.emit("text", '[串口] 判据 [%s] 命中%d个候选，逐个探活' % (describe(match), len(hits)), channel='A')
    results = {}
    for hit in hits:
        device = hit['device']
        results[device] = _probe_port(device, probe_fn, settings, raw)
        ok, note = results[device]
        runlog.emit("text", '[串口探测] %s：%s；%s' %
                    (device, '匹配' if ok else '候选未匹配', note), channel='A')
    passed = [device for device, (ok, _) in results.items() if ok]
    if len(passed) == 1:
        device = passed[0]
        return device, True, results[device][1]
    detail = '; '.join('%s: %s' % (device, res[1]) for device, res in results.items())
    msg = ('自动识别串口失败: 全部候选探活失败 (%s)' % detail if not passed else
           '自动识别串口失败: 多个端口应答: %s' % ' '.join(passed))
    runlog.record('SERIAL-PORT', subsystem='serial', text=msg,
                    tried=['%s: %s' % (device, result[1]) for device, result in results.items()],
                    snapshot={'判据': describe(match), '候选': list(results)})
    raise PortselError(msg)


def open_com(port=None, baud=DEFAULT_BAUD, raw=False, probe=True, *,
             bytesize=DEFAULT_BYTESIZE, parity=DEFAULT_PARITY,
             stopbits=DEFAULT_STOPBITS, match=None):
    """按显式参数打开串口；省略port时筛选候选并要求唯一探活应答。

    match支持vid/pid/serial/desc。显式port优先，探活失败仍尝试打开并保留失败凭据；
    probe=False时自动选口要求唯一候选。全部线路参数同时用于探活和正式连接。
    """
    _LIVE.clear()
    automatic = port is None
    settings = _serial_kw(baud, bytesize=bytesize, parity=parity, stopbits=stopbits)
    bad = [key for key in (match or {}) if key not in _KEYS]
    if bad:
        raise PortselError('判据里有不认识的键 %s(只认 %s)' % (bad, list(_KEYS)))
    if port is None:
        port, ok, why = _resolve_com(match, probe, settings, raw)
    elif probe:
        ok, why = _probe_port(port, _require_probe(), settings, raw)
        runlog.emit("text", '[串口] 显式指定 %s，握手: %s' % (port, why), channel='A')
    else:
        ok, why = False, '没做探活(probe=False)'
    ser = _open_port(port, settings, raw)
    _record_proof(port, ok, why)  # 正式打开成功后才登记本次凭据。
    runlog.emit('text', '[串口选择] 已%s %s，串口通道已打开%s' %
                ('自动选择' if automatic else '选择', port,
                 '；已收到管理芯表钟应答' if ok else '；未确认管理芯应答'), channel='B')
    return ser


# ============================ 离线自检(不碰真串口) ============================
class _P(object):
    """假 ListPortInfo —— 自检只喂它, 一条真串口都不枚举。"""

    def __init__(self, device, vid=None, pid=None, serial_number=None, description=""):
        self.device, self.vid, self.pid = device, vid, pid
        self.serial_number, self.description = serial_number, description
        self.hwid = "USB VID:PID=%04X:%04X" % ((vid or 0), (pid or 0))


def _selftest():
    from common.runlog import ensure_utf8_stdout
    ensure_utf8_stdout()
    CP = dict(vid=0x10C4, pid=0xEA60, description="Silicon Labs CP210x USB to UART Bridge")
    chk = []
    A = [_P("COM3", serial_number="0001", **CP)]
    B = [_P("COM3", serial_number="0001", **CP), _P("COM1", serial_number="0002", **CP)]
    X = [_P("COM1", vid=0x0403, pid=0x6001, description="FTDI FT232R")]

    chk.append(([c["device"] for c in candidates({"vid": 0x10C4, "pid": 0xEA60}, A)] == ["COM3"],
                "VID:PID 命中"))
    chk.append((candidates({"vid": 0x10C4, "pid": 0xEA60}, B) != [] and
                [c["device"] for c in candidates({"vid": 0x0403}, B)] == [],
                "别的桥(FTDI)不被误收"))
    chk.append(([c["device"] for c in candidates({"serial": "0002"}, B)] == ["COM1"],
                "serial 钉死 → 唯一"))
    chk.append(([c["device"] for c in candidates({"desc": "cp210x"}, B)] == ["COM1", "COM3"],
                "desc 子串命中且**大小写无关**(结果按口名排序)"))
    chk.append((candidates({"vid": 0x10C4}, X) == [], "候选为空 = 合法(不抛)"))

    def _raises(fn):
        try:
            fn()
            return None
        except PortselError as e:
            return str(e)

    e = _raises(lambda: pick({"vid": 0x10C4}, B))
    chk.append((e is not None and "COM1" in e and "COM3" in e, "多候选 pick → 抛且列出(**不取第一个**)"))
    e = _raises(lambda: pick({"vid": 0x10C4}, X))
    chk.append((e is not None and "没有串口满足" in e, "0 候选 pick → 抛, 不静默返回"))
    e = _raises(lambda: pick({"VID": 0x10C4}, A))
    chk.append((e is not None and "不认识的键" in e, "拼错的键 → 抛(不许静默不筛)"))
    chk.append((pick({"serial": "0001"}, A) == "COM3", "单候选 pick → 就它"))

    # 传输半边: exchange_bytes 的鸭子类型契约(替身只需五个动作), 且 quiet 只关 stdout、不关事件流
    # ⚠ 2026-09-20 改: 原先钉的是**前五个位置参数的名字**(`co_varnames[:5]`), 于是日志字形那次
    #   给 exchange_bytes 加 `peer`/`what` 两个参数时, 这个自检红了一条 —— 红得**没有道理**: 它想证的
    #   "quiet 是一份实现的一个开关"与'它排在第几位'无关。改判它**在不在参数表里、默认是不是 False**
    #   (默认 False = 照常打印, 这是"quiet 只关给人看的那一路"的落点), 并把该有的几个参数一并点名。
    _args = exchange_bytes.__code__.co_varnames[:exchange_bytes.__code__.co_argcount]
    chk.append((set(("ser", "frame", "wait", "tag", "peer", "what", "quiet")) <= set(_args)
                and exchange_bytes.__defaults__[-1] is False,
                "exchange_bytes 收 quiet=(轮询免刷屏, 一份实现一个开关)"))
    chk.append((callable(set_probe) and callable(probe_installed), "探活装配点齐备"))
    # 「没装探针时 open_com 不许静默放过」: 只判"那句话说没说清楚", **不真去装** ——
    # 自检不许改全局状态(装了别的探针会把后来 p698 的装配顶成"分叉")。
    chk.append(("没有探活函数" in str(_probe_missing_msg()), "没装探针 → 有话说(**不许静默放过**)"))

    ok = all(c for c, _ in chk)
    for c, name in chk:
        runlog.emit("text", "  [%s] %s" % ("PASS" if c else "FAIL", name), channel='A')
    runlog.emit("text", "meterlib.transport 自检: %s (%d/%d)" % ("OK" if ok else "FAIL",
                                             sum(1 for c, _ in chk if c), len(chk)), channel='A')
    return 0 if ok else 1


def write_bytes(ser, data, *, deadline=None):
    """写完全部字节并刷新发送缓冲；保留接收缓冲。"""
    if ser is None:
        raise RuntimeError('串口尚未打开')
    remaining, written = memoryview(data), 0
    try:
        while remaining:
            budget = None if deadline is None else deadline - time.monotonic()
            if budget is not None and budget <= 0:
                raise TimeoutError('发送事务预算耗尽')
            timed_write = getattr(ser, 'write_with_timeout', None)
            count = timed_write(remaining, budget) if timed_write is not None and budget is not None else ser.write(remaining)
            if type(count) is not int or not 0 < count <= len(remaining):
                raise OSError(f'传输写入返回非法字节数: {count!r}/{len(remaining)}')
            written += count
            remaining = remaining[count:]
        ser.flush()
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('发送完成时事务预算已耗尽')
    except Exception as exc:
        exc.bytes_written = written
        raise


def read_bytes(ser, size=256):
    if ser is None:
        raise RuntimeError('串口尚未打开')
    return ser.read(min(size, max(1, getattr(ser, 'in_waiting', 0))))


if __name__ == "__main__":
    raise SystemExit(_selftest())
