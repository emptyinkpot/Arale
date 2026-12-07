# -*- coding: utf-8 -*-
"""spi_link —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from swdbg import breakpoint
from meterlib.p698 import encode_request

from application.meter import Meter

from common import judge
from common.judge import rec
from application.services_debug.energy import kwh_num




# ==================== 7-4『通信 · 路由扩展模组、计量芯 —— SPI 链路冒烟』(2026-09-21 建) ====================

#   判过原文『请求帧类型/周期恒稳定、落位值随帧更新 ⇒ 管理芯只轮询读取、不自计算』。
#   本行只有计量芯 SPI 通道可冒烟; 扩展模组交互与加解密路由 = 开发标注未实现 ⇒ 不给断点、不测。
#
# ---- 链路事实(源码 `Platform/Communicate.c:986-1055` + 编译产物双证) ----
#   · `Run_TaskVessel` 是一台三格状态机 `switch(g_SPIStep)`:
#       格 0(:994) 组一张固定读请求 → `SpiWriteDMA`(:1006) → 自增
#       格 1(:1010) 清 512B 接收缓冲 → `SpiReadDMA`(:1015) → 自增
#       格 2(:1019) 找起始符 0x68 → 查结束符 0x16 / 查 FCS → `Save_Caculator_Data`(:1039) 落位 → 归零回格 0
#     一整个周期只有**一个** `SpiWriteDMA` 调用点(:1006), 故"每停一次 :1006"就是"每转一圈"。
#   · 请求内容 = 常量表 `TAB_GetBoxData`(Communicate.c:917-921, 离线 .out 现读 `sizeof` = 29)
#     整表拷贝(:999), 之后只有两处逐轮变化: `[9..14]` 表地址(:1001 `Get_MeterAddr`)与
#     `[16..17]` 帧头校验(:1003-1004)。两处都只随**表地址**走, 不随表内数据走
#     ⇒ 同一块表上每轮的 29 字节应当**一字不差**。
#   · 落位动作 `Save_Caculator_Data(:959-975)` 自己不换算, 转发给四个 `Save_*_Data`; 底层是
#     `Spread_NormalData`(DLT698App.c:15873) 的 `RevCopy_Data(pStru->OutBuf, pStru->InBuf, len)`
#     —— **逐字节倒序直拷**(Common.c:306), 没有乘除加减。`SET698` 分支先把 `InBuf` 跳过 1 字节
#     类型码(:15959)再拷 `len` 字节 ⇒ `g_Volt[0]`(INT32U, TaskMetering.c:263) 的内存四字节
#     = 帧内 `+59..+62` 的倒序, 按小端读出正好是该四字节的大端值。`g_Volt[0]` 就是 698 的
#     A 相电压 `0x20000201`(读出链 TaskMetering.c:1187 `value = g_Volt[id-ID_Ua]/100`)。
#   · 帧布局(偏移都相对 `STR1_Index` = 起始符 0x68 在 `g_SPIMBuff` 里的位置; 落位表见
#     TaskMetering.c:5011-5032 / TaskTime.c:1075 / kWhData.c:368 起):
#         +5..+10   表地址 6B             +24..+29  日期时间 6B(1B 类型码 + 5B 值)
#         +32..+37  计量芯系统状态字 6B   +58..+62  电压 5B(1B 类型码 + 4B 大端值)
#         +63..+67  电流 5B               +110..    电能每类 9B
#         +331      结束符 0x16
#   · `STR1_Index` 不是全局量, 是 `Run_TaskVessel` 的静态局部量(Communicate.c:987), 只能按
#     `'Run_TaskVessel'::STR1_Index` 读; 它在 `:1042` 每轮归零 ⇒ 只在"当轮停在 :1039"时有意义。
#
# ---- 为什么这么判(每条钥匙对应『判过』的哪半句) ----
#   · ① / ② 是『请求帧类型/周期恒稳定』那一半: ① 三拍逐字节全等 ⇒ 请求里没有一个字节随表内数据走;
#     ② 每次请求之后、下次请求之前都等到一次落位 ⇒ 不是"光发不收", 轮询是**闭合**的。
#   · ③ / ④ 是『落位值随帧更新』那一半: ③ 帧内日期时间域逐拍递增 ⇒ 落进来的是**新帧**, 不是把
#     同一帧复读; ④ 上一拍帧里的电压值 == 这一拍 `g_Volt[0]` ⇒ 落位是**直拷**, 管理芯没算过。
#   · ⑤ 是黑盒那一侧: SPI 链路送来的量在 698 上真的出得来 —— 链路断了这一条先塌。
#
# ⚠ ③ 用日期时间域而不是电压做"随帧更新": 空载台面上电压恒定, 相邻两拍读到的电压**本来就该相等**,
#   拿它判"更新"会把固件的正确行为判成不满足。时间域是这块表上唯一**必然**逐秒前进的域。
# ⚠ ④ 比的是"上一拍停住时读到的帧内字节"与"这一拍停住时读到的 `g_Volt[0]`" —— 停住那一刻
#   `Save_Caculator_Data` 还没跑, `g_Volt` 里装的正是**上一帧**落位的结果, 两边刚好隔一帧。
#   两拍相邻(同一条 SPI 循环里前后两圈), 空载电压在两圈之间不变, 故这一比是稳的。
# ⚠ ② 判的是"每次请求之后都等得到一次落位", **不是"每拍都无重发"** —— 重发的两个触发支路
#   (`:1035` 尾字节非 `0x16`、`:1037` FCS 不过)是固件对不合格帧的**设计支路**, 由链路帧合格率
#   决定, 不由轮询纪律决定; 拿它判固件等于拿链路的帧合格率判固件(见 12301 那段 ⚠)。
#   故本项**显式交替**等(请求 → 落位 → 请求 …), 判"等落位那一次等到了没有"。
# ⚠ `Session.other_hits` 数出来的 `:1006` / `:1039` 整场次数是**下界** —— 放行到下一次
#   `wait_only` 之间那一小段没人轮询队列, 落在那一窗里的命中会被丢掉。所以那两个数只配
#   当台面事实写进 detail(记每拍重发与否也是这个用途), **不许拿它们定红绿**。
# ⚠ 没会话时 ①②③④ 一律记 `ok=None`(没做成) —— 不拿另一种观测的读数去顶; ⑤ 照做。

SPI_REQ_LEN = 29                       # sizeof(TAB_GetBoxData), 离线 .out 现读


SPI_REQ_PRE = 0x5A                     # 请求帧前导 4 字节


SPI_FRAME_HEAD = 0x68                  # 起始符


SPI_FRAME_TAIL = 0x16                  # 结束符


SPI_TAIL_OFF = 331                     # 结束符相对起始符的偏移


SPI_DT_OFF = 24                        # 日期时间域(1B 类型码 + 7B 值); 长度 --8 见 TaskTime.c:1075


SPI_DT_LEN = 8


SPI_DT_TYPE = 0x1C                     # D_DateTimeS(28) = octet-string(SIZE(7)), DLT698App.c:151


SPI_VOLT_VAL_OFF = 59                  # 电压值 4 字节(= 电压域偏移 58 跳掉类型码)


SPI_VOLT_LEN = 4


SPI_VOLT_OAD = "20000201"              # A 相电压(白盒链 g_Volt[0])



# ---- ⑤ 那一问的**应答**形态(与上面那几行是两条链: 上面是 SPI 帧里, 这里是 698 线上) ----
# 来历见 `spi_volt_from_ud` 的逐字节说明; 常量的**名字即含义**, 不另设表。
SPI_GET_SERVICE = 0x85                 # Get-Response 服务字节


SPI_GET_NORMAL = 0x01                  # GetResponseNormal 类型字节


SPI_GET_DATA = 0x01                    # OAD 之后的结果标签: 01=带数据(00=出错, 其后才是 DAR)


SPI_VOLT_TYPE = 0x12                   # D_LongUnsigned(18): 无符号 16 位


SPI_VOLT_ANS_LEN = 2                   # 上面那类型的值字节数(大端)


SPI_VOLT_APDU_MIN = 9 + SPI_VOLT_ANS_LEN   # 判形态时至少要看到的长度(尾随那两个 00 不参与判)




def spi_req_vars():
    """`:1006` 停住时要读的表达式表: 状态机格号 + 要发出去的 29 字节。"""
    return tuple(["g_SPIStep"] + spi_req_keys())




def spi_req_keys():
    """要发出去的那 29 个字节的表达式键 —— 与 `spi_req_vars()` **按同一段代码生成**, 不许另写一份。

    脚本要自己解这 29 字节(它发的帧、它读的镜像是同一批), 故这串键是**公开接口**;
    `vars_bytes(vals, keys)` 直接吃它。"""
    return ["((unsigned char *)g_SPIMBuff)[%d]" % i for i in range(SPI_REQ_LEN)]




def spi_land_keys():
    """`:1039` 要读的四串键 —— **具名字段**, 不许按位置解包(加一列就惊动所有解包处)。

    · `index` 起始符偏移(`Run_TaskVessel` 的静态局部量);
    · `dt`    帧内时间域 8 字节(+`SPI_DT_OFF`);
    · `volt`  帧内电压值 4 字节(+`SPI_VOLT_VAL_OFF`);
    · `gvolt` 已落位的 `g_Volt[0]` 四字节。
    """
    i = "'Run_TaskVessel'::STR1_Index"
    dt = ["((unsigned char *)g_SPIMBuff)[%s+%d]" % (i, SPI_DT_OFF + k) for k in range(SPI_DT_LEN)]
    volt = ["((unsigned char *)g_SPIMBuff)[%s+%d]" % (i, SPI_VOLT_VAL_OFF + k)
            for k in range(SPI_VOLT_LEN)]
    gv = ["((unsigned char *)&g_Volt[0])[%d]" % k for k in range(SPI_VOLT_LEN)]
    return {"index": i, "dt": dt, "volt": volt, "gvolt": gv}




def spi_land_vars():
    """`:1039` 停住时要读的表达式表: 起始符偏移 + 帧内时间域 + 帧内电压 + 已落位的 g_Volt[0]。"""
    k = spi_land_keys()
    return tuple([k["index"]] + k["dt"] + k["volt"] + k["gvolt"])




def spi_volt_vars():
    """落位**之后**那一停(`TaskMetering.c:5035`)要读的表达式表: 帧内电压 + 刚落位的 g_Volt[0]。

    ⚠ 为什么 ④ 必须换到这个停点: 比的是"来值 == 存值", 而这**两样要在同一帧、同一刻**才可比。
      `:1039` 那个停点在 `Save_Caculator_Data` **调用之前** —— 那一刻 `g_Volt` 装的是**上一帧**
      落位的结果, 于是"第 1 拍的帧"只能跟"第 2 拍的 g_Volt"跨拍配。而两拍之间夹着几次落位
      **不由我们决定**(实测 `log/7_4_spi_link_20260921_104429.log`: 两次观测到的 `:1039` 之间还
      夹了一次没被等待的 `:1039`), 跨拍配就配错了帧 —— 出来的差(实测 35~102 mV, 符号还不一致)
      会被读成"固件算过", 而固件只是在抽样另一个时刻。
      `:5035`(`TaskMetering.c` 电压段的 `Spread_StructArray` 之后、下一个域的 `info.Type` 那一行)
      落在**同一次落位之内**, 两个量天然同帧, 不需要任何跨拍假设。"""
    k = spi_land_keys()
    return tuple(k["volt"] + k["gvolt"])




def vars_bytes(vals, keys):
    """从 `{表达式: 文本}` 里按 keys 取一串字节; **任一读不到 → None**(不当 0 顶)。"""
    out = []
    for k in keys:
        n = kwh_num(vals.get(k))
        if n is None:
            return None
        out.append(n & 0xFF)
    return bytes(out)




def spi_volt_from_ud(ud):
    """698 读 A 相电压(`0x20000201`) 应答的 APDU → 原始整数(0.1V) | None。

    应答逐字节形态(固件 `DLT698App.c:4582 CMD_GetRequestNormal` 写 + `:15873 Spread_NormalData` 展开):
        `85 01 <PIID> <OAD4> <结果标签> <类型码> <值 N 字节大端> [00 00]`
      · `85`(+`01` GetResponseNormal) 服务字节, `<PIID>` 回显(`:4355-4356`);
      · OAD 之后那一字节是**结果标签**: `01` = 带数据, `00` = 出错且其后 1 字节是 DAR
        (`:4601-4602` 与 `:4675-4677` 两支都这么写) —— 它**不是**类型码, 别顺着读;
      · A 相电压的类型码 = `0x12`(`D_LongUnsigned = 18`, `:142`), 值 **2 字节大端**
        (`:15902` len=2, `:15977 RevCopy_Data` 反序拷出);
      · 末尾那 2 字节是 Follow_Report + Follow_TimeTag(都是 `00`), 本函数不看它们。
    换算: `TAB_NormalObj` 该条 `scale = -1`(`:1031`) ⇒ 原始值 × 0.1 = 伏(1239 → 123.9 V)。
    不是这个形态一律 None —— 不猜、不截, 免得把"帧没收到"糊成"值是 0"。"""
    b = bytes(ud or b"")
    if len(b) < SPI_VOLT_APDU_MIN or b[0] != SPI_GET_SERVICE or b[1] != SPI_GET_NORMAL \
            or b[7] != SPI_GET_DATA or b[8] != SPI_VOLT_TYPE:
        return None
    return int.from_bytes(b[9:9 + SPI_VOLT_ANS_LEN], "big")




def spi_dt_key(b8):
    """帧内日期时间域 8 字节(1B 类型码 + 7B 值) → `(年, 月, 日, 时, 分, 秒)`; 形态不对 → None。

    线上那 7 个值字节依次是 `年Hi 年Lo 月 日 时 分 秒` —— 源码 `DLT698App.c:15994-16178`
    (`Spread_DateTime` 的 SET698 支): `year = InBuf[1]<<8 | InBuf[2]`, 循环里
    `OutBuf[i] = InBuf[num+1-i]`(num=6) 把 `InBuf[7]/[6]/[5]/[4]/[3]` 依次摆成
    `秒/分/时/日/月` —— 所以**线序是年在前**, 落位到 `objtime` 才是 `秒分时日月年`。
    ⚠ 别照 `objtime` 的次序去读线上: 那会把 `07 EA 09 15 0A` 读成 `(月,日,时,分,秒)`
      = `(10, 21, 9, 234, 7)`(分 = 234) —— 一个当场就该看出形态不对的元组。
    ⚠ 本函数**返回 None 而不是硬折**: 类型码不是 `0x1C`(D_DateTimeS)或读不全时, 折出来的是
      别的域, 拿去比只会得到一个"看着像时间"的元组, 而 FAIL 会记到固件头上。
    ⚠ 编码是**二进制**不是 BCD(`0x15` 当日 = 21, BCD 该是 `0x21`); 按整数折即可 ——
      年用线上那 16 位本身(2026 就是 `0x07EA`), 别再减 2000。"""
    b = bytes(b8 or b"")
    if len(b) < SPI_DT_LEN or b[0] != SPI_DT_TYPE:
        return None
    return (b[1] << 8 | b[2], b[3], b[4], b[5], b[6], b[7])




SPI_FALSIFY = {
    "①": "请求随表内数据变 ⇒ 各拍字节不等",
    "②": "只发不收 ⇒ 每次等 :1039 都超时(落位口一次都不命中)",
    "③": "同一帧被反复落位 ⇒ 两拍时间域相等",
    "④": "落位时做过换算/取反 ⇒ 存值与来值对不上",
    "⑤": "链路断了 ⇒ 读不到或恒为 0",
}




def spi_link_criteria():
    """7-4 的**预设判据条目**。

    """
    return {
        "①": "请求恒为固定读: 停 Communicate.c:1006 连取三拍, 发出去的 29 字节(g_SPIMBuff[0..28], = sizeof(TAB_GetBoxData))逐字节全等, 且[0..3]=5A5A5A5A、[4]=0x68、[28]=0x16",
        "②": "轮询闭合: 每一拍 :1006 请求之后都等到一次 :1039 落位(发出请求要有帧回来并落位), 整场落位数 > 0",
        "③": "落位值随帧更新: 停 Communicate.c:1039 连取两拍, 帧内日期时间域(+24 起 8 字节 = 1B 类型码 0x1C + 7B 值, 线序 年 月 日 时 分 秒)第二拍 > 第一拍",
        "④": "落位是直拷不自算: 停 TaskMetering.c:5035(电压段落位之后)逐拍比, 帧内 +59 起 4 字节按大端折出的值 == 同一次落位刚落下的 g_Volt[0] 4 字节按小端折出的值",
        "⑤": "SPI 送来的量出得来: 698 读 0x20000201(A相电压)读得到且非零",
    }




def spi_link_roundtrip(ser, sess=None, bp_req=None, bp_land=None, bp_volt=None, n_rounds=3,
                       wait=3.0, timeout=60.0):
    """7-4 判过积木: 『请求帧类型/周期恒稳定、落位值随帧更新』。

    为什么这样切(每一步对应规格 ①~⑤ 的哪一条):
      · ⑤ —— 串口观测: 698 读 A 相电压。**先做** —— 之后停核会让串口帧变慢甚至丢,
        反过来的顺序会把这一条做成假 FAIL。
      · ① / ② —— 断点观测, 停 `Communicate.c:1006`(`SpiWriteDMA` 调用点, 每转一圈一次):
        ① 三拍 29 字节逐字节全等 + 形态校验; ② 每拍之后**显式**等一次 `:1039`, 判"等到了"
        —— 发出去的请求要有帧回来并落位。⚠ ② **不判"无重发"**: `:1035`(尾字节非 `0x16`)与
        `:1037`(CRC 不过)两支是固件对不合格帧的**设计支路**(重发、不落位), 让它参与判定
        等于拿链路的帧合格率判固件; 重发次数照记进 detail, 作台面事实。
      · ③ —— 断点观测, 停 `Communicate.c:1039`(`Save_Caculator_Data` 调用点):
        帧内日期时间域(8 字节, `spi_dt_key` 解码)逐拍递增。
      · ④ —— 断点观测, 停 `TaskMetering.c:5035`(电压段落位**之后**): 同一帧的 +59 起 4 字节
        == 刚落位的 `g_Volt[0]` 四字节(直拷、管理芯不自算)。**不跨拍配** —— 为什么见
        `spi_volt_vars()` 的 ⚠。
    返回 `(recs, why, scope)`; **scope 半途中止时是 `None`**(结构信号, 别让脚本嗅文案)。
    需先 enter_factory(698 读在厂内态下才稳)。

    `sess` 传 `ctx.g`(没会话就是 `None`, 那时 ①②③④ 记"没做成"); `bp_req`/`bp_land`/`bp_volt`
    传脚本里那三个模块级字面量 (文件, 行号)。三个断点占三个 FPB 槽(共 4 个)。
    """
    if n_rounds < 2:
        raise ValueError("n_rounds 至少要 2 —— ①要比多拍、②要比相邻两拍、③④要两拍")
    recs = []
    why = []

    def add(name, ok, detail, crit=None, obs=judge.SERIAL, falsify=None):
        recs.append(rec(name, ok, detail, crit=crit, obs=obs, falsify=falsify))

    runlog.emit("text", "\n== 7-4 计量芯 SPI 链路冒烟 (Communicate.c:1006 发请求 / :1039 落位) ==", channel='A')

    # ---------- ⑤ SPI 送来的量在 698 上出得出(串口观测) ----------
    ud = Meter.attach(ser).exchange(encode_request('read', 0, SPI_VOLT_OAD), chip='管理芯', timeout=wait)['apdu']
    uv = spi_volt_from_ud(ud)
    runlog.emit("text", "   698 GET %s(A相电压) → %s" % (
        SPI_VOLT_OAD,
        ("整数 %d (报文单位 0.1V ⇒ %.1f V)" % (uv, uv / 10.0)) if uv is not None
        else "没读到单标量应答, 原文 %s" % (bytes(ud or b"").hex(" ").upper() or "(静默)")), channel='A')
    add("⑤ 698 读 %s(A相电压)读得到且非零" % SPI_VOLT_OAD,
        None if uv is None else (uv != 0),
        ("读到 %d(%.1f V)" % (uv, uv / 10.0)) if uv is not None
        else "没读到单标量应答(原文 %s)" % (bytes(ud or b"").hex(" ").upper() or "(静默)"),
        crit="⑤", falsify="链路断了 ⇒ 读不到或恒为 0")

    # ---------- ①②③④ 断点观测 ----------
    if sess is None:
        why.append("本次没有断点会话(没接 J-Link, 或用户指定只做黑盒) ⇒ 判①②③④ 没做成")
        runlog.emit("text", "   [白盒] %s" % why[-1], channel='A')
        # ⚠ `falsify` 这几条**照样得写**: 缺了它, 判据会打出"认领它的证据答不出『什么固件会让它
        #   FAIL』"—— 那是对**没做成**的制度性抱怨, 与本次没接 J-Link 无关, 读的人会当成固件嫌疑。
        for _c, _t, _f in (("①", "请求恒为固定读", "请求随表内数据变 ⇒ 各拍字节不等"),
                           ("②", "轮询闭合", "只发不收 ⇒ 每次等 :1039 都超时(落位口一次都不命中)"),
                           ("③", "落位值随帧更新", "同一帧被反复落位 ⇒ 两拍时间域相等"),
                           ("④", "落位是直拷不自算", "落位时做过换算/取反 ⇒ 存值与来值对不上")):
            add("断[%s] %s" % (_c, _t), None, "半途中止: " + why[-1],
                crit=_c, obs=judge.DEBUG, falsify=_f)
        return recs, why, "ok"

    REQ_VARS, LAND_VARS, VOLT_VARS = spi_req_vars(), spi_land_vars(), spi_volt_vars()
    _rk = spi_req_keys()
    _lkk = spi_land_keys()
    _i, _dk, _vk, _gk = _lkk["index"], _lkk["dt"], _lkk["volt"], _lkk["gvolt"]
    no_req = sess.set_break(bp_req)
    no_land = sess.set_break(bp_land)
    no_volt = sess.set_break(bp_volt)
    runlog.emit("text", "   [白盒] 断[A] %s → bp %s (SPI 固定读请求口) / 断[B] %s → bp %s (数据落位口) / "
          "断[C] %s → bp %s (电压段落位之后)"
          % (breakpoint.text(bp_req), no_req, breakpoint.text(bp_land), no_land,
             breakpoint.text(bp_volt), no_volt), channel='A')
    runlog.emit("text", "   [白盒] 三个口都是**自然停**、没有触发动作: 断[A] 每转一圈一次, 断[B] 每收住一帧一次, "
          "断[C] 紧跟断[B] 同一次落位之内。", channel='A')
    reqs, lands, volts, closed = [], [], [], []
    n_hits0 = len(sess.other_hits)     # 本段开跑前的掠过数 —— 结束时按批号数出整场发:落
    try:
        for k in range(n_rounds):
            last_req = (k == n_rounds - 1)
            r = sess.wait_only(no_req, timeout=timeout, vars=REQ_VARS, drop=last_req)
            reqs.append(r)
            hit = r.get("hit")
            if hit is None:
                runlog.emit("text", "   [白盒] 断[A] 第 %d 拍没等到(%s 在 %.0fs 内没命中)"
                      % (k + 1, breakpoint.text(bp_req), timeout), channel='A')
            else:
                b = vars_bytes(r.get("vars") or {}, _rk)
                runlog.emit("text", "   [白盒] 断[A] 第 %d 拍 停在 %s | g_SPIStep=%s | 要发出去的 29 字节 = %s"
                      % (k + 1, hit.where(), (r.get("vars") or {}).get("g_SPIStep"),
                         b.hex(" ").upper() if b else "(读不全)"), channel='A')
            if last_req:
                break
            n0 = len(sess.other_hits)
            # 末一次落位口顺手撤掉(drop=True = 趁停住撤, 见 breakpoint.clear_breaks 的 ⚠)
            l = sess.wait_only(no_land, timeout=timeout, vars=LAND_VARS,
                               drop=(k == n_rounds - 2))
            lands.append(l)
            skipped = [h.bkptno for h in sess.other_hits[n0:]]
            closed.append(str(no_req) not in skipped)
            lh = l.get("hit")
            if lh is None:
                runlog.emit("text", "   [白盒] 断[B] 第 %d 拍没等到(%s 在 %.0fs 内没命中)"
                      % (k + 1, breakpoint.text(bp_land), timeout), channel='A')
            else:
                v = l.get("vars") or {}
                runlog.emit("text", "   [白盒] 断[B] 第 %d 拍 停在 %s | STR1_Index=%s | 帧内时间域 %s | "
                      "帧内电压 %s | g_Volt[0] %s"
                      % (k + 1, lh.where(), v.get(_i),
                         (vars_bytes(v, _dk) or b"").hex(" ").upper() or "(读不全)",
                         (vars_bytes(v, _vk) or b"").hex(" ").upper() or "(读不全)",
                         (vars_bytes(v, _gk) or b"").hex(" ").upper() or "(读不全)"), channel='A')
                runlog.emit("text", "      ↑ 停住那一刻 `Save_Caculator_Data` 还没跑, 故 `g_Volt` 装的是**上一帧**的结果", channel='A')
            # 断[C]: 同一次落位之内、电压段**已经**落位之后 —— ④ 的来值与存值在这一刻同帧可比。
            vt = sess.wait_only(no_volt, timeout=timeout, vars=VOLT_VARS,
                                drop=(k == n_rounds - 2))
            volts.append(vt)
            vh = vt.get("hit")
            if vh is None:
                runlog.emit("text", "   [白盒] 断[C] 第 %d 拍没等到(%s 在 %.0fs 内没命中)"
                      % (k + 1, breakpoint.text(bp_volt), timeout), channel='A')
            else:
                vv = vt.get("vars") or {}
                runlog.emit("text", "   [白盒] 断[C] 第 %d 拍 停在 %s | 帧内电压 %s | 刚落位的 g_Volt[0] %s"
                      % (k + 1, vh.where(),
                         (vars_bytes(vv, _vk) or b"").hex(" ").upper() or "(读不全)",
                         (vars_bytes(vv, _gk) or b"").hex(" ").upper() or "(读不全)"), channel='A')
        # ---- ① 请求恒为固定读 ----
        miss = sum(1 for r in reqs if r.get("hit") is None)
        if miss:
            add("断[A] ① 请求恒为固定读", None,
                "%d/%d 拍没等到 %s 命中 ⇒ 本次没做成, 不据此判固件"
                % (miss, n_rounds, breakpoint.text(bp_req)),
                crit="①", obs=judge.DEBUG, falsify="请求随表内数据变 ⇒ 各拍字节不等")
        else:
            bs = [vars_bytes(r.get("vars") or {}, _rk) for r in reqs]
            if any(x is None for x in bs):
                add("断[A] ① 请求恒为固定读", None,
                    "有拍数的 29 字节没读全(断点停在 g_SPIMBuff 的空洞区间?) ⇒ 本次没做成",
                    crit="①", obs=judge.DEBUG, falsify="请求随表内数据变 ⇒ 各拍字节不等")
            else:
                same = all(x == bs[0] for x in bs)
                pre_ok = bs[0][0:4] == bytes([SPI_REQ_PRE] * 4)
                head_ok = bs[0][4] == SPI_FRAME_HEAD
                tail_ok = bs[0][-1] == SPI_FRAME_TAIL
                add("断[A] ① 请求恒为固定读", same and pre_ok and head_ok and tail_ok,
                    "%d 拍各 %d 字节逐字节%s相同; 首拍 %s; 前导 5A5A5A5A=%s [4]=0x68=%s [28]=0x16=%s"
                    % (n_rounds, SPI_REQ_LEN, "" if same else "**不**", bs[0].hex(" ").upper(),
                       "对" if pre_ok else "**不对**", "对" if head_ok else "**不对**",
                       "对" if tail_ok else "**不对**"),
                    crit="①", obs=judge.DEBUG,
                    falsify="请求随表内数据变 ⇒ 各拍字节不等")
        # ---- ② 轮询闭合 ----
        # 判的是"发出去要有帧回来并落位"(`got`)。**不判"每拍都无重发"** —— 那条把
        # `Communicate.c:1035`(尾字节非 0x16)与 `:1037`(CRC 不过)两支的"帧不合格就 g_SPIStep
        # 归零、重发、不落位"当成故障, 而它是源码里写明的**设计支路**, 链路上有一次抖动就会走到。
        # 重发照记不误(`closed` + 发:落计数), 记作**台面事实**摆在 detail 里, 不让它定固件的红绿。
        # ⚠ "只发不收"的固件仍然红: 每一次等 `:1039` 都会超时 ⇒ `got` 全 False。
        # ⚠ 这两个数是**下界**: `other_hits` 只收"等在别的断点上时掠过"的那些, 没人轮询队列的
        #   那一小窗里落下的命中收不到(见 12020 那条 ⚠)。所以它们只配当台面事实报, 不许当比值用。
        # ⚠ `bkptno` 从 MI 来的是**字符串**, 比它一律 `str(...)` 对 `str(...)`(同 12248 行)。
        n_send_hit = (sum(1 for h in sess.other_hits[n_hits0:] if str(h.bkptno) == str(no_req))
                      + sum(1 for r in reqs if r.get("hit") is not None))
        n_land_hit = (sum(1 for h in sess.other_hits[n_hits0:] if str(h.bkptno) == str(no_land))
                      + sum(1 for l in lands if l.get("hit") is not None))
        if not lands:
            add("断[A] ② 轮询闭合", None,
                "一拍都没等到落位口, 配不出间隔 ⇒ 本次没做成",
                crit="②", obs=judge.DEBUG,
                falsify="只发不收 ⇒ 每次等 :1039 都超时(落位口一次都不命中)")
        else:
            got = [(l.get("hit") is not None) for l in lands]
            add("断[A] ② 轮询闭合", all(got),
                "%d 个间隔: 每次请求之后等到落位口 = %s; "
                "整场 :1006 至少 %d 次 / :1039 至少 %d 次(下界, 见 sess.other_hits); "
                "每拍是否无重发 = %s(重发是固件对不合格帧的设计支路, 只记台面事实, 不参与判定)"
                % (len(got), got, n_send_hit, n_land_hit, closed),
                crit="②", obs=judge.DEBUG,
                falsify="只发不收 ⇒ 每次等 :1039 都超时(落位口一次都不命中)")

        # ---- ③ 落位值随帧更新 ----
        seen = [l for l in lands if l.get("hit") is not None]
        if len(seen) < 2:
            add("断[B] ③ 落位值随帧更新", None,
                "只等到 %d 拍落位口(要 2 拍) ⇒ 本次没做成, 不据此判固件" % len(seen),
                crit="③", obs=judge.DEBUG, falsify="同一帧被反复落位 ⇒ 两拍时间域相等")
        else:
            dts = [vars_bytes(l.get("vars") or {}, _dk) for l in seen[:2]]
            ks = [None if x is None else spi_dt_key(x) for x in dts]
            if any(x is None for x in dts) or any(k is None for k in ks):
                add("断[B] ③ 落位值随帧更新", None,
                    "帧内时间域这一次没读全、或不是 D_DateTimeS(%#04x + 7B 值) 形态(%s / %s) "
                    "⇒ 本次没做成, 不据此判固件"
                    % (SPI_DT_TYPE,
                       "没读全" if any(x is None for x in dts) else dts[0].hex(" ").upper(),
                       "没读全" if any(x is None for x in dts) else dts[1].hex(" ").upper()),
                    crit="③", obs=judge.DEBUG, falsify="同一帧被反复落位 ⇒ 两拍时间域相等")
            else:
                k1, k2 = ks
                add("断[B] ③ 落位值随帧更新", k2 > k1,
                    "第 1 拍帧内时间域 %s → (年,月,日,时,分,秒)=%s; 第 2 拍 %s → %s; 第二拍%s第一拍"
                    % (dts[0].hex(" ").upper(), k1, dts[1].hex(" ").upper(), k2,
                       "晚于" if k2 > k1 else "**不晚于**"),
                    crit="③", obs=judge.DEBUG,
                    falsify="同一帧被反复落位 ⇒ 两拍时间域相等")

        # ---- ④ 落位是直拷不自算(在**同一次落位之内**比 —— 不跨拍配) ----
        # 停点是电压段落位之后的 `TaskMetering.c:5035`: 帧内那 4 字节与刚落位的 `g_Volt[0]`
        # 是同一帧、同一刻, 不需要任何"这两拍是相邻轮"的假设(旧写法就栽在那个假设上, 见
        # `spi_volt_vars` 的 ⚠)。逐拍都比, 全对上才算。
        vs = [v for v in volts if v.get("hit") is not None]
        pairs = []
        for v in vs:
            vv = v.get("vars") or {}
            f, g = vars_bytes(vv, _vk), vars_bytes(vv, _gk)
            if f is not None and g is not None:
                pairs.append((f, g))
        if not pairs:
            add("断[C] ④ 落位是直拷不自算", None,
                "等到 %d 拍落位口, 但一拍也没等到电压段落位之后的那个停点(或读数没读全) "
                "⇒ 本次没做成, 不据此判固件" % len(vs),
                crit="④", obs=judge.DEBUG, falsify="落位时做过换算/取反 ⇒ 存值与来值对不上")
        else:
            # 帧内 4 字节大端 = 来值; `g_Volt[0]` 内存小端 = 存值(`RevCopy_Data` 一次倒序直拷)。
            cmp_ = [(int.from_bytes(f, "big"), int.from_bytes(g, "little")) for f, g in pairs]
            bad = [(f, g, a, b) for (f, g), (a, b) in zip(pairs, cmp_) if a != b]
            f0, g0 = pairs[0]
            a0, b0 = cmp_[0]
            add("断[C] ④ 落位是直拷不自算", not bad,
                "%d 拍各比一次(同一次落位之内): 第 1 拍帧内 +%d 起 4 字节 %s(大端 = %d) ⇔ "
                "刚落位的 g_Volt[0] 四字节 %s(小端 = %d); %s"
                % (len(pairs), SPI_VOLT_VAL_OFF, f0.hex(" ").upper(), a0,
                   g0.hex(" ").upper(), b0,
                   "每一拍都逐字节对上(直拷)" if not bad
                   else "**%d/%d 拍对不上**(如帧内 %s = %d ⇔ g_Volt %s = %d) —— 落位这一侧改过值, "
                        "不是直拷" % (len(bad), len(pairs), bad[0][0].hex(" ").upper(), bad[0][2],
                                      bad[0][1].hex(" ").upper(), bad[0][3])),
                crit="④", obs=judge.DEBUG,
                falsify="落位时做过换算/取反 ⇒ 存值与来值对不上")
        return recs, why, "ok"
    finally:
        # 撤断点只能在停住态(见 `breakpoint.clear_breaks` 的 ⚠: 核一跑起来 MI 命令就石沉大海)。
        # 正常路径上两处 `drop=True`/`_drop_bp` 已经撤干净, 这里是**兜底**: 某一拍没等到时断点
        # 还挂在槽里, 留着它自己会把核撂停, 其后每条串口帧整帧无应答 —— 表象与"表死机"一模一样。
        try:
            if sess.breakpoints():
                sess.ensure_stopped()
                sess.clear_breaks()
        finally:
            sess.ensure_running()
