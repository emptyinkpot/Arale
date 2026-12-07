# -*- coding: utf-8 -*-
"""aa80_swd —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog

from application.services_debug import watch
from common.judge import rec




# ============================ AA80 ↔ SWD 两通路逐字节对照(**表的属性**, 不是通路的属性) ============================
# 它证的是「`swdbg` 与串口白盒返回值可无缝互替」这句话 —— 只能靠两条通路在**同一时刻**读**同一批变量**、
# 逐字节比才谈得上证。2026-09-10 自 `swdbg/selftest.py` 迁出, 理由是它要**同时**握着两条通路与那块表
# (要 COM3 + 画像的 WATCH_VARS/STABLE_VARS); 留在 swdbg 里, 本包就永远离不开 project。
#
# 判据(表在跑, 这点很关键): 每个变量按 **SWD → AA80 → SWD** 读三次 ——
#   SWD 两次相同 ⇒ 该变量此刻**静止** ⇒ AA80 必须与它逐字节相等, 不等即 FAIL(真不等价);
#   SWD 两次不同 ⇒ 此刻**在动**(`g_HisTime` 这种秒表) ⇒ 三读无法定案, 记"漂移";
#                  但 stable 变量(结算绝不能碰的稳定态)出现漂移本身就是异常 ⇒ FAIL。
_XS_FALSIFY = {
    "①": "两条通路读到的东西真不一样(AA80 的区内偏移换算错了, 或 SWD 按绝对地址读的其实是另一处)"
         " ⇒ 静止变量上两边字节不等",
    "②": "`STABLE_VARS` 里登记为稳定的变量其实在动 ⇒ 结算/计量过程读到的那个'稳定态'是假的",
}




def aa80_vs_swd_criteria():
    """两通路对照的预设条目(源 = `scripts/_check_aa80_vs_swd.py` docstring 的「判据」那节)。

    ⚠ 它**不认领任何子项** —— 这是通路等价性的一条自证, 不是某个子项的判据。
    """
    return {
        "①": "静止变量上 AA80 与 SWD 逐字节相等(SWD 前后两读相同的那一档)",
        "②": "`STABLE_VARS` 里的变量在三次读期间不漂移",
    }




def aa80_vs_swd_compare(ser, names, pb, *, stable=(), resolve=None, read_aa80=None):
    """两通路逐字节对照(库内单点, 脚本不留)。返回 `(recs, details, scope)`。

    两条通路**都由调用方注入**, 与本模块的层纪律一致(本文件不许 import swdbg):
      · `pb`       —— J-Link 会话对象, 只要能 `read_abs(addr, size) -> bytes`(`swdbg.probe.Probe`);
      · `resolve`  —— 变量名 → `(绝对地址, 长度)`(脚本传 `swdbg.resolve.resolve`);
      · `read_aa80`—— 变量名 → `bytes|None` 的串口读(脚本传 `commands.watch_vars` 那一支)。
    `stable` = 那一批"绝不能碰的稳定态"变量名(出现漂移即异常, 不是正常抖动)。
    ⚠ 没给 `read_aa80` 就自己按串口读(库内已有的 `watch_vars`)。
    """
    read_aa80 = read_aa80 or (lambda nm: watch.watch_vars(ser, [nm]).get(nm))
    stable = set(stable or ())
    recs, details = [], []
    n_static = n_drift = n_bad = 0
    runlog.emit("text", "\n===== AA80(串口) vs SWD(J-Link) 逐字节对照: %d 个变量 =====" % len(names), channel='A')
    for name in names:
        az = resolve(name) if resolve else None
        if not az:
            recs.append(rec("① %s 可定址" % name, False, "画像未登记该变量", crit=None))
            details.append("%s: 不可定址" % name)
            n_bad += 1
            continue
        addr, size = az
        a1 = pb.read_abs(addr, size)            # SWD 第 1 读
        aa = read_aa80(name)                    # 串口读(夹在两次 SWD 之间)
        a2 = pb.read_abs(addr, size)            # SWD 第 2 读
        if aa is None:
            recs.append(rec("① %s AA80 有应答" % name, None, "串口读失败(无应答)", crit=None))
            details.append("%s: AA80 无应答" % name)
            n_bad += 1
            continue
        if a1 != a2:
            ok = name not in stable
            n_drift += 1
            recs.append(rec("① %s 在动" % name, True if ok else False,
                            "SWD %s → %s, AA80 %s —— %s"
                            % (a1.hex(" "), a2.hex(" "), aa.hex(" "),
                               "非 stable, 属正常抖动" if ok else "**stable 变量不该动**"),
                            crit="②" if not ok else None,
                            falsify=_XS_FALSIFY["②"] if not ok else None))
            details.append("%s: 漂移" % name)
            continue
        same = (aa == a1)
        n_static += 1
        recs.append(rec("① %s AA80 == SWD" % name, same,
                        a1.hex(" ").upper() if same
                        else "SWD=%s AA80=%s" % (a1.hex(" ").upper(), aa.hex(" ").upper()),
                        crit="①", falsify=_XS_FALSIFY["①"]))
        details.append("%s: %s" % (name, "一致" if same else "不一致"))
        if not same:
            n_bad += 1
        else:
            recs.append(rec("② %s 静止期间不漂移" % name, True, "SWD 两次读数相同",
                            crit="②", falsify=_XS_FALSIFY["②"]))
    runlog.emit("text", "   -- 静止可比 %d / 漂移 %d / 不一致或无应答 %d --" % (n_static, n_drift, n_bad), channel='A')
    return recs, details, "AA80 ↔ SWD 两通路对照"
