"""帧目录查询、离线预演及测试命令行。"""
from common import runlog
import json
import sys
import time
from meterlib.transport import open_com
from common.runlog import ensure_utf8_stdout
from application.services_debug.commands import (
    SMOKE_ACTIONS_EXTRA, SMOKE_DEFAULT, SPECS, _OVERLAY_PATH, _catalog_exchange, _hex, _norm_chip, _one, _searchable, _snapshot, chip_of, machine_verdict, resolve, retarget_frame, send, smoke_verdict, specs_for, verbs, verdict_exit
)

def smoke(wait=3.0, actions=False, raw=False, repeat=1, _json=False):
    """在线冒烟验收: 开一次 COM3, 按电池逐帧发送并用传输层硬判过.
    全部 PASS -> HEALTHY(exit 0); 有 FAIL -> UNHEALTHY(exit 1). --actions 才发冻结动作."""
    ids = list(SMOKE_DEFAULT) + (list(SMOKE_ACTIONS_EXTRA) if actions else [])
    specs = []
    for i in ids:
        m = resolve(i)
        if len(m) != 1:
            runlog.emit("text", "冒烟: 帧 %r 在目录无唯一匹配(%d 条), 先修 SPECS" % (i, len(m)), channel='A')
            return 2
        specs.append(m[0])
    try:
        ser = open_com(raw=raw)
    except Exception as e:
        reason = "open_com 失败: %s" % e
        runlog.emit("text", "\n==== SMOKE RESULT: UNHEALTHY ====", channel='A')
        runlog.emit("text", reason, channel='A')
        if _json:
            _pjson({"result": "UNHEALTHY", "reason": reason, "items": []})
        return 1
    transport = "RawCom(ctypes 直连)" if getattr(ser, "raw_com", False) else "pyserial COM3 9600 8E1"
    rounds = max(1, repeat)
    runlog.emit("text", "冒烟: %d 帧 x %d 轮 | 传输: %s%s" % (len(specs), rounds, transport,
                                            "  [含写记录动作]" if actions else ""), channel='A')
    items = []
    try:
        for rnd in range(1, rounds + 1):
            if rounds > 1:
                runlog.emit("text", "\n--- 第 %d 轮 ---" % rnd, channel='A')
            for s in specs:
                frame = _hex(s)
                frame, rx, response = _catalog_exchange(ser,frame,wait,s)
                v, reason = smoke_verdict(s, rx, response)
                items.append({"round": rnd, "id": s["id"], "name": s["name"],
                              "kind": s.get("kind"), "transport": transport,
                              "tx_len": len(frame), "rx_len": len(rx),
                              "rx": rx.hex(" ").upper() if rx else "",
                              "verdict": v, "reason": reason})
                tag = str(rnd) if rounds > 1 else ""
                runlog.emit("text", "SMOKE %-3s %-38s %-5s %s" % (tag, s["id"], v, reason), channel='A')
    finally:
        ser.close()

    order, byid = [], {}
    for row in items:
        if row["id"] not in byid:
            byid[row["id"]] = []
            order.append(row["id"])
        byid[row["id"]].append(row)
    runlog.emit("text", "\n--- 汇总(按帧, %d 轮) ---" % rounds, channel='A')
    nfail = 0
    for fid in order:
        rows = byid[fid]
        worst = "FAIL" if any(r["verdict"] == "FAIL" for r in rows) else "PASS"
        nfail += (worst == "FAIL")
        runlog.emit("text", "  %-38s %s  (%d/%d 轮 PASS)" % (fid, worst,
                                               sum(r["verdict"] == "PASS" for r in rows), len(rows)), channel='A')
    healthy = nfail == 0
    runlog.emit("text", "\n==== SMOKE RESULT: %s ====" % ("HEALTHY" if healthy else "UNHEALTHY"), channel='A')
    runlog.emit("text", "说明: 硬判只证 链路+组帧+应答结构 健康; 数值/是否真落库看 runcase + IAR evidence。", channel='A')
    if _json:
        _pjson({"result": "HEALTHY" if healthy else "UNHEALTHY", "transport": transport,
                "rounds": rounds, "items": items})
    return 0 if healthy else 1

CASES = {
    "4-1": {
        "name": "瞬时冻结: 进厂内 -> 广播瞬时冻结 -> 落库读回",
        "pre": "需开盖或已在厂内。4-1 是唯一需发触发帧的冻结事件。",
        "steps": [
            {"send": "645.factory", "expect": "应答尾 9F 00 D5 16 = 进厂内 OK(超时重发≤3)",
             "note": "前置动作: 后续冻结动作需厂内安全判定放行"},
            {"wait": 1.0, "note": "刚开/重开串口后稍等, 防 CP210x 桥瞬时静默"},
            {"send": "698.action.freeze.immed",
             "expect": "ActionResponse DAR=0 或静默; 判过= Save_FrezData(r0=13) 命中",
             "evidence": "IAR 断点 Save_FrezData/Write_FrezData (r0=13) 命中"},
            {"wait": 3.0, "note": "广播冻结触发表写 EEPROM, 会短暂不响应; 等回落再读回(实测约几十秒内恢复)"},
            {"send": "698.read.freeze.immed_block",
             "expect": "应答 85 03 含瞬时冻结记录(序号+冻结时间); 与触发前比出现新时标=已落库",
             "note": "记录读须走 GetRequestRecord; 时标需人工/IAR 核对"},
        ],
        "pass": "所有串口步骤无 FAIL; 落库由「GetRequestRecord 回读出现新冻结时标」或「IAR Save_FrezData 命中」二者取一证明。",
        "evidence": ["IAR Save_FrezData(r0=13) 命中", "回读记录 OAD 50000200 出现新时标"],
    },
    "4-2": {
        "name": "分钟冻结: 真实整分自然触发 -> 落库读回比对",
        "pre": "已在厂内或能开盖; 触发是固件真实整分边界(MSG_MinStep), 无触发帧, 需等待。",
        "steps": [
            {"note_only": True,
             "text": "不发送触发帧: 等待真实整分边界自然到点(Run_TaskFreeze 收 MSG_MinStep)。跨 1-2 个整分以累积记录; 观察 IAR Write_FrezData(:374) 写库。"},
            {"send": "698.read.freeze.min_block",
             "expect": "应答 85 03 含分钟冻结记录; 与 :374 写库内容比对; 无行=未落库或该通道未投运",
             "evidence": "时标落在真实整分且电量与固件写库一致"},
        ],
        "pass": "GetRequestRecord 读回时标落在真实整分且电量与固件 Write_FrezData 写库一致。",
        "evidence": ["回读记录 OAD 50020200", "IAR 断点 Write_FrezData(TaskFreeze.c:374)"],
    },
}

def _print_case(cid):
    c = CASES[cid]
    runlog.emit("text", "== 用例 %s | %s" % (cid, c["name"]), channel='A')
    runlog.emit("text", "前置:", c.get("pre", ""), channel='A')
    for i, st in enumerate(c["steps"], 1):
        if "send" in st:
            m = resolve(st["send"])
            extra = (" | %s" % m[0]["name"]) if len(m) == 1 else ""
            runlog.emit("text", "[%d] 发送 %s%s" % (i, st["send"], extra), channel='A')
            if st.get("expect"):
                runlog.emit("text", "     期望: %s" % st["expect"], channel='A')
            if st.get("evidence"):
                runlog.emit("text", "     证据: %s" % st["evidence"], channel='A')
            if st.get("note"):
                runlog.emit("text", "     注: %s" % st["note"], channel='A')
        elif "wait" in st:
            runlog.emit("text", "[%d] 等待 %.1fs" % (i, st["wait"]), channel='A')
        elif st.get("note_only"):
            runlog.emit("text", "[%d] (不发帧) %s" % (i, st.get("text", "")), channel='A')
    runlog.emit("text", "判过口径:", c.get("pass", ""), channel='A')
    if c.get("evidence"):
        runlog.emit("text", "证据来源:", " ; ".join(c["evidence"]), channel='A')

def plan(task=None):
    """打印用例/相关帧序列(不发). task 如 '4-1'/'4-2'/'common'."""
    if task is None:
        runlog.emit("text", "== 用例 ==", channel='A')
        for cid, c in CASES.items():
            runlog.emit("text", "  %-8s %s" % (cid, c["name"]), channel='A')
        runlog.emit("text", "用法: plan <用例id|tag> ; 例: plan 4-1", channel='A')
        return 0
    if task in CASES:
        _print_case(task)
        return 0
    matched = specs_for(task)
    runlog.emit("text", "任务 %s 无预定义用例; 该 tag 相关帧:" % task, channel='A')
    if not matched:
        runlog.emit("text", "  (无)  可用: cases / list / plan 4-1 / plan 4-2", channel='A')
        return 0
    for s in matched:
        runlog.emit("text", "  - %-38s %s" % (s["id"], s["name"]), channel='A')
        runlog.emit("text", "      期望: %s" % s.get("expect", ""), channel='A')
    return 0

def runcase(case_id, wait=3.0, dry=False, _json=False):
    """按序执行一个用例的帧步骤(整个用例只开一次串口). --dry 全程不碰 COM3."""
    if case_id not in CASES:
        raise KeyError("未知用例 %r; 可用: %s" % (case_id, ", ".join(CASES)))
    case = CASES[case_id]
    runlog.emit("text", "== runcase %s | %s%s" % (case_id, case["name"], "  [DRY]" if dry else ""), channel='A')
    runlog.emit("text", "前置:", case.get("pre", ""), channel='A')
    ser = None
    saw_factory = False
    any_fail = any_tbd = False
    n_send = 0
    rows = []
    try:
        if not dry:
            ser = open_com()
        for i, st in enumerate(case["steps"], 1):
            row = {"step": i}
            if "wait" in st:
                row["type"] = "wait"
                row["sec"] = st["wait"]
                runlog.emit("text", "[%d] 等待 %.1fs" % (i, st["wait"]), channel='A')
                if ser:
                    time.sleep(st["wait"])
            elif st.get("note_only"):
                row["type"] = "note"
                row["text"] = st.get("text", "")
                runlog.emit("text", "[%d] (不发帧) %s" % (i, st.get("text", "")), channel='A')
            else:
                row["type"] = "send"
                m = resolve(st["send"])
                if len(m) != 1:
                    row["verdict"], row["reason"] = "FAIL", "目录无/歧义帧 %r(匹配 %d)" % (st["send"], len(m))
                    any_fail = True
                    runlog.emit("text", "[%d] SEND %s -> FAIL: %s" % (i, st["send"], row["reason"]), channel='A')
                    rows.append(row)
                    continue
                s = m[0]
                n_send += 1
                if s["id"] == "645.factory":
                    saw_factory = True
                frame = _hex(s)
                row["id"], row["name"] = s["id"], s["name"]
                row["tx"] = frame.hex(" ").upper()
                if dry:
                    row["verdict"] = "DRY"
                    shown = frame.hex(" ").upper()
                    runlog.emit("text", "[%d] [DRY] send %-38s (%dB) %s" % (i, s["id"], len(frame), shown), channel='A')
                    runlog.emit("text", "     期望: %s" % (st.get("expect") or s.get("expect", "")), channel='A')
                    rows.append(row)
                    continue
                # 步骤头(`[%d]` 那个步号是**编排上下文**, 帧行上没有)与帧行并存:
                #   步骤头说"这是第几步", 帧行说"这一帧是什么协议/发给谁/干什么".
                runlog.emit("text", "[%d] send %s | %s" % (i, s["id"], s["name"]), channel='A')
                frame, rx, response = _catalog_exchange(ser,frame,wait,s)
                v, reason = machine_verdict(s, rx, response)
                row["rx"] = rx.hex(" ").upper() if rx else ""
                row["verdict"], row["reason"] = v, reason
                if s.get("needs_factory") and not saw_factory:
                    runlog.emit("text", "     WARN: 该帧需厂内(needs_factory); 若未先 645.factory 会 DAR=MatchAuth", channel='A')
                runlog.emit("text", "     期望: %s" % (st.get("expect") or s.get("expect", "")), channel='A')
                runlog.emit("text", "     VERDICT: %-4s %s" % (v, reason), channel='A')
                any_fail = any_fail or v == "FAIL"
                any_tbd = any_tbd or v == "TBD"
            rows.append(row)
    finally:
        if ser:
            ser.close()

    if dry:
        overall = "DRY"
    elif any_fail:
        overall = "FAIL"
    elif any_tbd:
        overall = "TBD"
    elif n_send == 0:
        overall = "PASS(无发送步骤)"
    else:
        overall = "PASS(串口侧)"
    runlog.emit("text", "\n--- case %s 汇总: %d 个 send 步骤" % (case_id, n_send), channel='A')
    runlog.emit("text", "RESULT: %s" % overall, channel='A')
    runlog.emit("text", "判过口径(科学判据, 需人工核对):", case.get("pass", ""), channel='A')
    if case.get("evidence"):
        runlog.emit("text", "证据来源:", " ; ".join(case["evidence"]), channel='A')
    if _json:
        _pjson({"case": case_id, "name": case["name"], "result": overall, "steps": rows})
    if overall == "DRY":
        return 0          # 预演成功本身即是成功(不碰串口, 无 PASS/FAIL 语义)
    return verdict_exit(overall)   # 契约单点: PASS*→0 / FAIL*→1 / TBD 等→2

def _pjson(obj):
    runlog.emit("text", json.dumps(obj, ensure_ascii=False, indent=2), channel='A')

def cmd_list(tag, as_json):
    rows = specs_for(tag) if tag else SPECS
    if as_json:
        _pjson({"frames": [_snapshot(s) for s in rows]})
        return 0
    if not rows:
        runlog.emit("text", "(无帧)", channel='A')
        return 0
    for s in rows:
        runlog.emit("text", "%-38s %-22s kind=%-6s tags=%s" % (s["id"], s["name"], s.get("kind", ""),
                                                 ",".join(s.get("tags", []))), channel='A')
    runlog.emit("text", "共 %d 条; 叠加层: %s" % (len(rows), _OVERLAY_PATH), channel='A')
    return 0

def cmd_search(kw, as_json):
    kw = (kw or "").strip()
    hits = [s for s in SPECS if not kw or kw.lower() in _searchable(s)]
    if as_json:
        _pjson({"query": kw, "matches": [_snapshot(s) for s in hits]})
        return 0
    if not hits:
        runlog.emit("text", "search %r: 无匹配" % kw, channel='A')
        return 1
    runlog.emit("text", "search %r: %d 条" % (kw, len(hits)), channel='A')
    for s in hits:
        runlog.emit("text", "  %-38s %-22s kind=%-6s oad=%-9s omd=%-9s tags=%s"
              % (s["id"], s["name"], s.get("kind", ""), s.get("oad", ""),
                 s.get("omd", ""), ",".join(s.get("tags", []))), channel='A')
    return 0

def cmd_show(token, as_json):
    s = _one(token, "show")
    if as_json:
        _pjson(_snapshot(s))
        return 0
    runlog.emit("text", "%s | %s" % (s["id"], s["name"]), channel='A')
    runlog.emit("text", "kind=%s tags=%s alias=%s" % (s["kind"], ",".join(s.get("tags", [])),
                                        ",".join(s.get("alias", []))), channel='A')
    if s.get("oad"):
        runlog.emit("text", "oad=%s" % s["oad"], channel='A')
    if s.get("omd"):
        runlog.emit("text", "omd=%s" % s["omd"], channel='A')
    hx = _hex(s)
    runlog.emit("text", "hex(%d B): %s" % (len(hx), hx.hex(" ").upper()), channel='A')
    runlog.emit("text", "expect:", s.get("expect", ""), channel='A')
    if s.get("evidence"):
        runlog.emit("text", "evidence:", s["evidence"], channel='A')
    if s.get("needs_factory"):
        runlog.emit("text", "needs_factory: True", channel='A')
    if s.get("check"):
        runlog.emit("text", "check:", s["check"], channel='A')
    if s.get("note"):
        runlog.emit("text", "note:", s["note"], channel='A')
    return 0

def cmd_dry(token, as_json, param=None, chip=None):
    s = _one(token, "dry")
    try:
        hx = _hex(s, param)
    except ValueError as e:
        runlog.emit("text", "DRY %s 无法组帧: %s" % (s["id"], e), channel='A')
        return 2
    note = ""
    if chip is not None:
        if s["kind"] not in ("action", "read"):
            runlog.emit("text", "DRY %s: --chip 只对 698 帧有效, 该帧是 %s(645), 645 无第二芯片地址" % (s["id"], s["kind"]), channel='A')
            return 2
        hx = retarget_frame(hx, chip)
        note = "  [改发 %s, AF=0x%02X]" % (chip_of(hx), _norm_chip(chip))
    if as_json:
        snap = _snapshot(s, param)
        snap["hex"], snap["len"] = hx.hex(" ").upper(), len(hx)
        if note:
            snap["chip"] = chip_of(hx)
        _pjson(snap)
        return 0
    runlog.emit("text", "DRY %s (%dB): %s%s" % (s["id"], len(hx), hx.hex(" ").upper(), note), channel='A')
    runlog.emit("text", "kind=%s expect: %s" % (s["kind"], s.get("expect", "")), channel='A')
    return 0

def cmd_cases(as_json):
    if as_json:
        _pjson({"cases": [{"id": cid, "name": c["name"]} for cid, c in CASES.items()]})
        return 0
    runlog.emit("text", "== 用例 ==", channel='A')
    for cid, c in CASES.items():
        runlog.emit("text", "  %-8s %s" % (cid, c["name"]), channel='A')
    runlog.emit("text", "执行: runcase <id> [--dry]", channel='A')
    return 0

def cmd_verbs(keyword=None, as_json=False):
    """列语义动词积木(活查询) → 0. keyword 子串过滤."""
    rows = verbs(keyword)
    if as_json:
        _pjson([{"name": n, "sig": s, "doc": d} for n, s, d in rows])
        return 0
    if not rows:
        runlog.emit("text", "(无动词匹配%s) 用 verbs 无参列全部" % ((" " + keyword) if keyword else ""), channel='A')
        return 0
    runlog.emit("text", "语义动词积木(首参 ser, 一行一个在脚本 main 拼; 活查询, 随库长大自动增): %d 个%s"
          % (len(rows), " 含[%s]" % keyword if keyword else ""), channel='A')
    for n, s, d in rows:
        runlog.emit("text", "  %-32s %s\n        %s" % (n, s, d), channel='A')
    return 0

def _strip_flags(argv):
    fl = {"json": False, "dry": False, "actions": False, "raw": False,
          "repeat": 1, "wait": 3.0, "param": None, "chip": None}
    out = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--json":
            fl["json"] = True
        elif a == "--dry":
            fl["dry"] = True
        elif a == "--actions":
            fl["actions"] = True
        elif a == "--raw":
            fl["raw"] = True
        elif a == "--repeat":
            i += 1
            if i < len(argv):
                try:
                    fl["repeat"] = max(1, int(argv[i]))
                except ValueError:
                    pass
        elif a.startswith("--repeat="):
            try:
                fl["repeat"] = max(1, int(a.split("=", 1)[1]))
            except ValueError:
                pass
        elif a == "--wait":
            i += 1
            if i < len(argv):
                try:
                    fl["wait"] = float(argv[i])
                except ValueError:
                    pass
        elif a.startswith("--wait="):
            try:
                fl["wait"] = float(a.split("=", 1)[1])
            except ValueError:
                pass
        elif a == "--param":
            i += 1
            if i < len(argv):
                fl["param"] = argv[i]
        elif a.startswith("--param="):
            fl["param"] = a.split("=", 1)[1]
        elif a == "--chip":
            i += 1
            if i < len(argv):
                fl["chip"] = argv[i]
        elif a.startswith("--chip="):
            fl["chip"] = a.split("=", 1)[1]
        else:
            out.append(a)
        i += 1
    return out, fl

def _cli(argv):
    ensure_utf8_stdout()
    args, fl = _strip_flags(argv)
    if not args:
        runlog.emit("text", __doc__, channel='A')
        cmd_cases(False)
        return 0
    cmd = args[0]
    try:
        if cmd == "list":
            return cmd_list(args[1] if len(args) > 1 else None, fl["json"])
        if cmd == "search":
            return cmd_search(args[1] if len(args) > 1 else "", fl["json"])
        if cmd == "show":
            if len(args) < 2:
                runlog.emit("text", "show 需帧 id/别名", channel='A'); return 2
            return cmd_show(args[1], fl["json"])
        if cmd == "dry":
            if len(args) < 2:
                runlog.emit("text", "dry 需帧 id/别名", channel='A'); return 2
            return cmd_dry(args[1], fl["json"], param=fl["param"], chip=fl["chip"])
        if cmd == "send":
            if len(args) < 2:
                runlog.emit("text", "send 需帧 id/别名", channel='A'); return 2
            res = send(args[1], wait=fl["wait"], _json=fl["json"], param=fl["param"],
                       chip=fl["chip"])
            if fl["json"]:
                _pjson(res)
            return verdict_exit(res.get("verdict"))   # 守住契约: FAIL 必须非 0
        if cmd == "smoke":
            return smoke(wait=fl["wait"], actions=fl["actions"], raw=fl["raw"],
                         repeat=fl["repeat"], _json=fl["json"])
        if cmd == "cases":
            return cmd_cases(fl["json"])
        if cmd == "verbs":
            return cmd_verbs(args[1] if len(args) > 1 else None, fl["json"])
        if cmd == "plan":
            return plan(args[1] if len(args) > 1 else None)
        if cmd == "runcase":
            if len(args) < 2:
                runlog.emit("text", "runcase 需用例 id; 可用: cases", channel='A'); return 2
            return runcase(args[1], wait=fl["wait"], dry=fl["dry"], _json=fl["json"])
        runlog.emit("text", "未知命令 %r" % cmd, channel='A')
        runlog.emit("text", __doc__, channel='A')
        return 2
    except KeyError as e:
        runlog.emit("text", "错误:", e, channel='A')
        return 2

def main():
    try:
        return _cli(sys.argv[1:])
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2

if __name__ == "__main__":
    raise SystemExit(main())
