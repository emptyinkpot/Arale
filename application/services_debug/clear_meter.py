# -*- coding: utf-8 -*-
"""clear_meter —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""

from application.services_debug.commands import event_advanced, send
from common.judge import rec



# ============================ 5-4『电表清零』判据(纯数据, 2026-09-10) ============================
# 与 bill_freeze_criteria/bill_freeze_evidence(4-6) 同一套: 预设条目 + 库内证据函数 → common/judge.py 汇总。
# **判据本体放库里**(测试脚本是薄操作清单), 脚本只认领/打印/拿退出码。
def clear_meter_criteria():
    """5-4「电表清零」的预设判据条目。

    与 3-2/4-6 同一套用法(见 common/judge.py): 测试**前**定死, 测试后只数它满足了几条。

    **条目与"谁认领它"是一对**: 下面四个 `clear_*_evidence()` 各认领一条; 声明了 `unprovable` 的那两条
    (①记录 / ⑦永久项)**不许**有认领者 —— 既说"证不了"又说"证到了"是两套话。
    声明不可证的条目照记「未证」并把理由印进结论, **不是豁免**。
    """
    return {
        "①记录": {"text": "清零落一条『电表清零』永久记录(清零事件为永久记录)",
                  "unprovable": "本台三条准入路都够不着(2026-09-10 实测坐实, 非推断):"
                                "①本地明文路(DLT645App.c:3171)受理要求 Is_EnablePrg() 为真, 而 :9247 落"
                                "Recd_ClrMeter 要求它为假 —— 同一帧里不可能既真又假 ⇒ 必跳过 :9249"
                                "(实测: 0x1A 受理回 9A 00 后读 30130B0A 恒 0 条);"
                                "②远程长帧路(:3148, 须 TAB_MeterSty.style==TP_Remote 且 LEN=0x1C 且"
                                "DI0=0x98)要求 g_KeyStat==KEY_Testing —— 本台**满足**(实测 g_KeyStat="
                                "0x12345678=KEY_Testing; ⚠ :3155 行内注释写的是「私钥下不允许」, 但比较的"
                                "常量是 KEY_Testing, 注释与代码不符, 别照抄注释) —— 可它还要求"
                                "g_AuthTimer!=0, 那只有过一次 645 安全认证会话才非 0(CMD645_DecodeCmd 首行"
                                "TaskRmtFee.c:1491 `g_AuthTimer==0` 即 ER_PSWD), 无认证密钥起不来会话;"
                                "③698 侧 430003 数据初始化: 时标/TP_Remote/KEY_Testing 三道判定本台全过, 但卡在"
                                "Chk_SafeMode → Get_ConnectSta(DLT698App.c:3635) 要求 ESAM 与服务器双认证"
                                "连接, 实测 DAR=0x14(MatchAuth)。要证须厂商给认证密钥, 或澄清本地路该不该落记录"},
        "②电量": "电量/需量被清(组合有功总电能 645 DI 00000000 归零)",
        "③冻结": "冻结记录被清(DLT645App.c:9257 Clear_FrezData(ID_AllFrez))",
        "④分区": "清空范围与固件选的分区**自洽**: 黑盒(分水岭记录还在不在) × 白盒(断[B] 读回的 `id` "
                 "是哪个分区)两种观测讲同一件事 —— 打架就是有一方错, 报代码侧",
        "⑤重建": "清后存储重建正常(记录对象仍可正常读写)",
        "⑥参数": "清后参数量归零: 上月总电量(20310200) / 上年总电量(20320200) / 电池工作时间(20130200) / "
                 "非法插卡次数(30271D00) / 当月绿码个数(280C0400) / 总绿码个数(280C0500) 六样全为 0"
                 "(DLT645App.c:9262 Clear_GreenCode_Data_And_Save / :9264 ID_MonthkWhZ / :9271 ID_BattWorkT / "
                 ":9278 ID_YearkWh / :9279 ID_NoLawNum —— 五处都落在 Clear_MeterData 的本地态分支里)",
        # 规范那一句「永久记录与序号基准保留」在 5-4 规格原文里, 而它在本台**判不了** ——
        #   「永久」那一档在固件里就是 `IE_ClrMeter..IE_RecdEnd` 这一段(只装 ID_ClrMeter 一条),
        #   `ID_AllMeter` 清到 IE_ClrMeter 为止、`ID_AllRecd` 清到 IE_RecdEnd(RecdData.c:815-822)。
        #   本台走本地路(编程态) ⇒ 固件选的是 `ID_AllRecd`(自定义清零)⇒ 那一段**本来就该被清**,
        #   照它记「永久项被误清」是拿固件自己的分支当尺子。要判这一条得走非编程态那一路。
        "⑦永久项": {"text": "规范「永久记录与序号基准保留」: 清后 `IE_ClrMeter` 那一档(装的是 ID_ClrMeter "
                           "『电表清零』那一条)仍在、序号基准不回退到 0",
                   "unprovable": "这一档在固件里就是 `IE_ClrMeter..IE_RecdEnd`(只装 ID_ClrMeter 一条), "
                                 "而本台只走得通本地路(编程态)⇒ 固件按 Is_EnablePrg() 选 `ID_AllRecd`"
                                 "(:9244), 它清到 IE_RecdEnd(RecdData.c:819-822)⇒ 那一段本就被清, "
                                 "读它「没了」只说明走了自定义清零, 说明不了规范违没违。"
                                 "要证须走非编程态那一路 —— 远程长帧(:3148)与 698 430003 两条都要认证, "
                                 "与判据 ① 同一个卡口(见 ① 的 unprovable)"},
    }




def clear_partition(id_text):
    """断[B] 读回的量 `id`(文本) → 清零主体走的那条记录分区: `"all"`=整库 / `"meter"`=截至电表清零 / None=认不出。

    定址: 该量的取值由 DLT645App.c:9244 按 Is_EnablePrg() 二选一给出(ID_AllRecd / ID_AllMeter),
    :9244→:9247 之间无人再写它, 所以 :9247 上读到的是刚算出来的那个。
    **认枚举名不认数字**: DWARF 里 gdb 回的是 `ID_AllRecd` 这样的名字; 硬编码数字去比会在换 gdb 版本
    或重编后恒不中(CLAUDE.md 调试链纪律 4)。认不出回 None ⇒ 判据判「未定论」, **不许猜** ——
    猜出来的分区会拿去当"记录库被清到哪"的判据, 那正是假通过。
    """
    s = (id_text or "").strip()
    if "ID_AllRecd" in s:
        return "all"
    if "ID_AllMeter" in s:
        return "meter"
    return None




_CLEAR_FALSIFY = {
    "④分区": "本地路不清整库(或非编程态却整库清) ⇒ 与 :9244 选的 id 分支矛盾; "
              "或两种观测讲的分区不一样",
    "③冻结": "清完后冻结记录序号一字未动(且非本台观测口径所致) / 序号反而推进 ⇒ 与 :9257 不符",
    "②电量": "有负载读数却清完没归零 ⇒ 与 :9255 Clear_CurkWh 不符",
    "⑤重建": "清完记录区后写参量落不下新记录(写本身回了 OK_FRAME 而 30120B0A 恒空) "
              "⇒ 清零把记录区的写指针/链表头一起废了, 存储没重建",
    "⑥上月用电量": "Clear_MeterData 落了 ID_MonthUsed 那一笔, 读回却仍非零",
    "⑦绿码个数": "Clear_MeterData 调了 Clear_GreenCode_Data_And_Save, 读回却仍非零",
    "⑧电池工作时间": "厂内态下 :9271 那一笔落了, 读回却仍非零(或该笔本该只走厂内态却走了厂外)",
    "⑨非法插卡次数": "本地表下 :9279 那一笔落了, 读回却仍非零(或该笔本该只走本地表却走了非本地表)",
    "⑪全程未中途返回": "任一步返回 FALSE ⇒ 停在 :3180 的 return ER_OTHER 而不到 :3186",
}




def clear_library_evidence(pre_keep, post_keep, partition, tag=""):
    """5-4 判据④「记录库被清到哪」: 黑盒(分水岭记录还在不在) × 白盒(`id` 是哪个分区) 是否自洽 → rec。

    为什么这条是 5-4 的要害: 判据①(清零记录新增)在本台**不可达**, 而"不可达"是个论断。本判据把它
    变成**可证伪的预测** —— DLT645App.c:9244 的 `id` 与 :9247 那道判定读的是同一个 Is_EnablePrg(), 于是:
      · id=ID_AllRecd → 走 :9247 为假那条 ⇒ :9249 落库必被跳过, 且 Platform/RecdData.c:819-822 把
        IE_RecdStr..IE_RecdEnd **整段**写 0 ⇒ 分水岭记录**必须没了**;
      · id=ID_AllMeter → 走 :9247 为真那条 ⇒ 只清到 IE_ClrMeter 为止(RecdData.c:815-817) ⇒ 分水岭
        记录**必须还在**, 且判据①本应可达。
    分水岭记录 = **落在电表清零记录之后**的那条(脚本取其一条稳定存在的, 如『编程』)。

    两种观测是两次**独立观测**(一条串口、一条断点), 一致才算数 —— 只看一边是假通过。
    **ok=None = 两种观测没凑齐**(没接 J-Link / 清前没基线): 那时条目记「未证」, **不拿"另一边看着对"顶上**。

    pre_keep/post_keep: `read_event_row` 的返回(dict, 取它的 "seq")。
    partition:          `clear_partition()` 的结果(None = 白盒没读回 id ⇒ 缺一种观测)。
    """
    bad = _CLEAR_FALSIFY["④分区"]
    s0 = (pre_keep or {}).get("seq")
    if s0 is None:
        return rec(tag or "记录库清空范围", None,
                   "清前读不到分水岭记录(本台无基线)—— 分水岭观测不到, 本判据无从判",
                   crit="④分区", falsify=bad)
    s1 = (post_keep or {}).get("seq")
    gone = s1 is None
    if partition is None:
        return rec(tag or "记录库清空范围", None,
                   "黑盒: 分水岭 清前 序号=%s 清后 %s; 白盒: 断[B] 没读回 `id`(没接 J-Link / 没命中)"
                   " —— 只有一种观测, 判不了" % (s0, "没了(整库被清)" if gone else "还在(序号=%s)" % s1),
                   crit="④分区", falsify=bad)
    if partition == "all":
        if gone:
            return rec(tag or "记录库清空范围", True,
                       "白盒 id=ID_AllRecd × 黑盒 分水岭 序号=%s→无 —— 两种观测一致: 本地路(编程态)走整库"
                       "分支 ⇒ :9247 的判定必被跳过 ⇒ 判据①在本台不可达**被实测坐实**(不再是推断)" % s0,
                       crit="④分区", falsify=bad)
        return rec(tag or "记录库清空范围", False,
                   "白盒 id=ID_AllRecd(应整库清) × 黑盒 分水岭 序号=%s→%s **没被清** —— 两种观测打架, "
                   "必有一方错, 报代码侧" % (s0, s1), crit="④分区", falsify=bad)
    if gone:
        return rec(tag or "记录库清空范围", False,
                   "白盒 id=ID_AllMeter(只清到电表清零为止) × 黑盒 分水岭 序号=%s→**没了** —— 实清范围"
                   "比白盒说的宽, 两种观测打架, 报代码侧" % s0, crit="④分区", falsify=bad)
    return rec(tag or "记录库清空范围", True,
               "白盒 id=ID_AllMeter × 黑盒 分水岭 序号=%s→%s 仍在 —— 两种观测一致: 非编程态分区 ⇒ :9247 的"
               "判定为真 ⇒ 判据①(清零记录新增)在本台**本应可达**, 请核判据①那一行" % (s0, s1),
               crit="④分区", falsify=bad)




def clear_freeze_evidence(cls_name, pre, post, tag=""):
    """5-4 判据③「冻结记录被清」(DLT645App.c:9257 Clear_FrezData(ID_AllFrez)) → rec。"""
    nm = tag or "%s冻结被清" % cls_name
    bad = _CLEAR_FALSIFY["③冻结"]
    s0 = (pre or {}).get("seq")
    if s0 is None:
        return rec(nm, None, "%s冻结 清前就读不到记录 —— 本台无基线, 无从比对" % cls_name,
                   crit="③冻结", falsify=bad)
    s1 = (post or {}).get("seq")
    if s1 is None:
        return rec(nm, True, "%s冻结 清前 序号=%s → 清后读不到该记录(已被清)" % (cls_name, s0),
                   crit="③冻结", falsify=bad)
    if s1 < s0:
        return rec(nm, True, "%s冻结 清前 序号=%s → 清后 序号=%s(被清/重置)" % (cls_name, s0, s1),
                   crit="③冻结", falsify=bad)
    if s1 == s0:
        # **ok=None 而不是 True/False** 的理由必须跟着记录走 —— 否则这一条会被读成"冻结没被清 = 固件坏了"。
        return rec(nm, None,
                   "%s冻结 清前 序号=%s → 清后 序号=%s 一字未动, 与 :9257 Clear_FrezData(ID_AllFrez) "
                   "的预期不符。不判过也不判不过: 本表结算/小时冻结记录写【外部存储】(画像 NOTES 第1条"
                   "『管理芯 RAM 无命名台账顶序号』), 若 698 读回的正是外部存储那份, 那它就不是固件刚清"
                   "的那份 —— 这种口径下本台**看不到**清没清。要证须换观测口径" % (cls_name, s0, s1),
                   crit="③冻结", falsify=bad)
    return rec(nm, False, "%s冻结 序号 由 %s **升到** %s —— 清零后反而多出一条, 报代码侧" % (cls_name, s0, s1),
               crit="③冻结", falsify=bad)




def clear_elec_evidence(pre, post, di="00000000", tag=""):
    """5-4 判据②「总电能归零」 → rec。0 负载台面上这条**没有区分力**, 如实记 ok=None(不许当通过)。"""
    def hx(b):
        return b.hex(" ").upper() if b else "(无应答)"
    nm = tag or "总电能 %s 归零" % di
    bad = _CLEAR_FALSIFY["②电量"]
    if pre is None or post is None:
        return rec(nm, None, "读不到(清前=%s 清后=%s)" % (hx(pre), hx(post)), crit="②电量", falsify=bad)
    if any(pre) and not any(post):
        return rec(nm, True, "清前=%s → 清后=%s(归零)" % (hx(pre), hx(post)), crit="②电量", falsify=bad)
    if not any(pre):
        return rec(nm, None,
                   "清前=%s 本就是全 0 —— 0 负载台面上『清过』与『没清』读数一模一样, 本判据在本台"
                   "**无区分力**; 照报, 不当通过" % hx(pre), crit="②电量", falsify=bad)
    return rec(nm, False, "清前=%s → 清后=%s **未归零**, 报代码侧" % (hx(pre), hx(post)),
               crit="②电量", falsify=bad)




def clear_rebuild_evidence(pre_prog, write_ok, post_prog, tag=""):
    """5-4 判据⑤「清后存储重建正常」: 清完记录库**再落一条新记录**, 看它落不落得下 → rec。

    证法(不需要任何密钥, 台面今天就能跑): 清零后调一次 645 0x14 写参量 —— 该路落库只以
    `comSta == OK_FRAME` 为判定(DLT645App.c:2926 `Recd_Program645`), 与判据①那些准入条件无关;
    写完读 30120B0A(编程记录)。落得下 ⇒ 记录对象清完仍可读写; 落不下而写本身成功 ⇒ :9247 把记录区
    (Platform/RecdData.c:819-822 整段写 0)的写指针/链表头一并废了, 那正是"清完再也记不下事"的真实
    故障形态 —— 本判据把它变成可证伪的预测。

    pre_prog/post_prog: `read_event_row(ser, PROGRAM_EV)` 的返回(清后写前 / 写完读); 清后写前通常是
      `seq=None`(库刚被清), `event_advanced` 已把"前条无记录"当正常, 不算失败。
    write_ok: 写参量这件事本身成没成(`billday_rw_roundtrip` 的 all_ok)。**没成就记 ok=None** ——
      前置没发生 → 既不是"重建成功"也不是"重建失败", 别拿它充数。
    """
    nm = tag or "清后记录库重建"
    bad = _CLEAR_FALSIFY["⑤重建"]
    if not write_ok:
        return rec(nm, None,
                   "落库触发(645 0x14 写参量)本身没成 / 被拒 —— 没产生新记录, 本条**未证**; "
                   "这既不是重建成功, 也不构成重建失败(前置就没走通)", crit="⑤重建", falsify=bad)
    ok, why = event_advanced(post_prog, pre=pre_prog)
    # ⚠ 这里 `ok is None` **不单列一支**: 上面 `write_ok` 已经确立"落库触发被受理了"这个前提
    #   (串口层 OK_FRAME), 前提成立之后"读不回记录"就是代码侧的事(存储没重建), 不是"没做成"。
    #   别把 `event_advanced` 的三态无脑照搬 —— 它自己不知道调用方手上有没有那个前提。
    if ok:
        return rec(nm, True,
                   "清后写参量落库读回正常(编程记录 %s) —— 记录对象清零后仍可正常读写" % why,
                   crit="⑤重建", falsify=bad)
    return rec(nm, False,
               "写参量成功了(串口层 OK_FRAME)却落不下编程记录(%s) —— 记录区清零后写不进去, "
               "存储没重建, 报代码侧" % why, crit="⑤重建", falsify=bad)




# ============================ 5-x 事件触发积木(清零/事件清零/跳合闸 · 2026-09-10) ============================
# 三个 645 触发动作: 发命令(低风险/高风险各异) → 由固件自动落一条事件记录 → 再用 read_event_row 读回判过。
# 帧布局源与常量见文件头 5-x 段; 三帧均【未实测】, 首次发前先 dry。
def clear_meter(ser, wait=3.0):
    """发送 → 管理芯: 645 0x1A 电表清零(触发 5-4『电表清零』事件记录) → verdict. 本函数自打印.
    ⚠ 高风险动作: 清空 电量/需量/冻结, 并落一条永久『电表清零』记录(DLT645App.c:9249 Recd_ClrMeter)。
    前置: 先 enter_factory(编程态 Is_EnablePrg 才过 :3166 判定)。"""
    return send("645.clear.meter", wait=wait, ser_shared=ser)["verdict"]




def clear_event(ser, wait=3.0):
    """发送 → 管理芯: 645 0x1B 事件清零(触发 5-5『事件清零』记录) → verdict. 本函数自打印.
    ⚠ 固件简单路径【只认全清 0xFFFFFFFF】(DLT645App.c:3355: dis!=FFFFFFFF→ER_D0D1); 按标识部分清
    (如 0x033000FF)只能走远程/加密 LEN=0x1C 路, 本台不可用 → 本动词只发全清。
    前置 enter_factory。副作用: 清事件块 + 落一条永久『事件清零』记录(Recd_ClrEvent)。"""
    return send("645.clear.event", wait=wait, ser_shared=ser)["verdict"]
