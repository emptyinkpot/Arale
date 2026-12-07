# -*- coding: utf-8 -*-
"""softver —— 应用层。判据/取数/渲染在这儿; 协议机制仍在 application.services_debug.commands。"""
from common import runlog
from common.gdbvalue import gdb_bytes
from swdbg import breakpoint
from application import operations as app_ops
from application import objects as _objects698

import meterlib.p645 as _defs_p645

# 本模块使用的混测布局、样例、等待参数；从旧工程画像迁入，数值保留。
SV_ID = "EZ315-003-KP15-A287-V0014-260827"

SV_ID_B = SV_ID.encode("ascii")

SV_ID_REV = SV_ID_B[::-1]

SV_VER_BYTES = len(SV_ID_B)

SV_IDS = 8

SV_MOD = 10 ** SV_IDS

SV_APP_LO, SV_APP_HI = 0x4000, 0x80000

SV_FORMS = ("长度字节+正文", "纯正文", "八位位组串(0A+长度+正文)")

from meterlib.p698 import encode_request

from application.meter import Meter

from common import judge
from swdbg import elf as elfsym
from application.services_debug.commands import oad_ud_data, read_param_di
from common.judge import rec




# ============================================================================
# 16-2 软件要求 · 软件比对
# ============================================================================

#   开发状态 = 已实现(读版本/程序集成标识 + 升级内真比对); 电子签名未实现
#   可达性   = 可测(读+比对); 数字签名核对 = 未实现, 不测
#   断点     = 断[A] DLT698App.c:8916 / 断[B] DLT645App.c:6188 / 断[C] DLT698App.c:17586
#   判过: 读值 = 本机 K_SoftVersion 且三段校验和逐字可算; 升级校验拒掉 CRC/版本不符的包
#   判不过/待核: 签名核对不做(代码未实现, 与开发表一致)
#
# ---- 读侧有三条路; 各自的"放进去的字节是正序还是反序"是**读源码读出来的**, 不是猜的 ----
#   · 698 内部软件版本 OAD `0xFF3005`: `Get_NormalData`(`Application\DLT698App.c:6882`)里
#     `switch (pOAD[0]<<16 | pOAD[1]<<8 | pOAD[2])`(:6930)命中 `case 0xFF3005`(:8915-8917),
#     执行 `RevCopy_Data(&buff[0], TAB_SoftVer, sizeof(TAB_SoftVer))`(:8916)。
#     `RevCopy_Data`(`Platform\Common.c:306-313`)是**反序拷贝** ⇒ 那一刻 `buff` 里是发布标识的**反序**。
#     ⚠ 但**线上那 32B 是正序** —— 后半程还有一次翻转: 四个 OAD 的共享尾部 `:8924` 调
#       `Spread_StructArray` → 八位位组串走 `Spread_OctString`(`:15310`)的 `GET698` 支,
#       它在 `:15435` 又做一次 `RevCopy_Data(pStru->OutBuf, pStru->InBuf, len)`
#       (`Spread_NormalData` `:15977` 对数值型同样反向 —— 这是 698 的编码方向)。
#       两次相抵 ⇒ **线上 = 正序, `buff` = 反序**。整条链是「源码读出来 + 实测对过」的:
#       实跑里 `buff`(`断[A]` @`:8921`)与线上逐字节互为反转, 两种载荷(32 字符版本串 / 8 字符数字串)都对上。
#       ⚠ 判据**必须把这两半分开写**: 串口那半比正序, 断点那半比反序 —— 只照 `RevCopy_Data` 一处推,
#         会把「固件对、判据错」误报成固件 FAIL, 并把 ②c 那条独立的分区自洽关系一起带歪(见 ②a/②c)。
#   · 645 读版本 DI `04CC0000`(线上序 `00 00 CC 04`): `CMD_ReadData`(:913)在 `LEN == 0x04` 时按
#     **末个 DI 字节**分派, `DI3 == 0x04` → `CMD_ReadData04`(:5319); 其内
#     `switch (DI0 | DI1<<8 | DI2<<16)` = `0xCC0000` 命中 :6187-6191:
#       `Copy_Data(&pFrame[DAT0], &TAB_SoftVer[0], sizeof(TAB_SoftVer));`
#       `Copy_Data(&pFrame[DAT0+sizeof(TAB_SoftVer)], (INT8U*)&TAB_MeterSty, sizeof(TAB_MeterSty));`
#     `Copy_Data` 是**顺序拷贝** ⇒ 数据域**前 32B = 发布标识的正序**, 其后紧跟表型结构。
#   · 645 厂内标定读版本 DI `E1000000`(线上序 `00 00 00 E1`): 同一处分派, `DI3 == 0xE1` →
#     `ST_FactoryReadCMD`(:826); 其选择子 `DI0|DI1<<8|DI2<<16|DI3<<24` = `Calibrate_SoftVersion`
#     (`Platform\Metering.h:323` `#define Calibrate_SoftVersion 0xE1000000`)→ :840-844:
#     `memcpy(&pu8Frame[DAT0], TAB_SoftVer, sizeof(TAB_SoftVer));`
#     `Reverse_Data(&pu8Frame[DAT0], sizeof(TAB_SoftVer));`  ⇒ 数据域 = 发布标识的**反序**。
#   ⚠ **这两条 645 路是两段不同的代码、字节序相反** —— 规格栏把 `0xCC0000` 与 `:840` 写在同一行
#     (程序解释那句「645 读版本→…case 0xCC0000(厂内标定 Calibrate_SoftVersion …:840)」),
#     照它读会以为只有一条路。两条都测 ⇒ "两处拷贝方向相反"这件事本身也落了证据。
#
# ---- 三段程序集成标识: 口径(照源码写在这儿, 不照标准猜) ----
#   `Application\DLT698App.c:8880-8913` 一个 switch 管四个 OAD:
#     `0xFF3002` 整片 FLASH / `0xFF3003` 出厂区 [`FLASH_BASE`, `FLASH_APP_BASE`) /
#     `0xFF3004` 应用区 [`FLASH_APP_BASE`, `FM_FLASH_SIZE`) (三者都 `goto Caculatate_Firmware_ID`) /
#     `0xFF3005` 版本字符串(见上)。三个区走同一段:
#       `u32 = 0; while (u32Size--) { u32 += *(INT32U*)(u32Adr); u32Adr += 4; }`
#     = **逐 32 位小端字相加, 只留低 32 位**(溢出截尾, 不另处理)。
#   `:8901 LHEX_nBCD(buff+9, u32, 4)`(`Platform\Common.c:100-114`): 每轮 `j = dword%100`,
#     再拆成高低 nibble 存进 `pDest[i]` —— **低位那一对先写**; `:8902-8913` 那八行再把每个字节
#     按 nibble 互换取出一位数字 ⇒ `buff[0..7]` = `("%08d" % (u32 % 10**8))` 的**倒序**
#     (最低位在最前)。再经共享尾部那次 `Spread_OctString` 翻转(见上一条 ⚠)⇒
#     **线上那 8 个字符 = `"%08d" % (u32 % 10**8)`, 最高位在最前** —— 两个形态各归一半判据,
#     函数就是 `sv_digits`(线上)与 `sv_digits_buff`(buff), 后者是前者的倒序。
#   ⚠ **本库只实现"给定字节按这个口径重算"**(`sv_digits` + `swdbg.elf.wordsum`);
#     口径本身住这段注释里 —— 换一版固件改了累加方式, 那两个纯函数**不会自己知道**。
#
# ---- 应用区那一段为什么"与填充假设无关"(这条决定判据②a 敢不敢报) ----
#   `swdbg.elf.image(0x4000, 0x80000)` 的覆盖计数 == 区间长(实测 507904/507904, APP 的
#   PT_LOAD 段首尾相接铺满)⇒ 一个填充字节都用不到 ⇒ 重算出来的值与本台"未编程区读回 0x00 还是
#   0xFF"无关。整片(`0xFF3002`)与出厂区(`0xFF3003`)则**含 boot 区** [0, 0x4000), 而 boot 是另一个
#   IAR 工程(`EZ315-FM33A0610EV-Boot`), 它的 `.out` **不在本卡带的固件声明里**
#   (`project/ez315_fm33a0610.meta.json` 的 `firmware` 块只声明并指纹 APP 一个镜像)
#   ⇒ 那两段算不出可信的离线对照值, 见判据②b 的 unprovable 声明。
#
# ---- 判据条目 ----
#   ①a/①b/①c = 三条读路各自"读回的就是本机发布标识"(序各自不同);
#   ②a = 应用区累加和逐字可算; ②c = 三段分区自洽;
#   ②b/③/④ = 本台**证不了**的三条(逐条写清为什么、要证还得做什么, 见 softver_criteria)。
# ============================================================================








SOFTWARE_VERSION_OAD = _objects698.SOFTWARE_VERSION_OAD


SOFTWARE_TOTAL_OAD = _objects698.SOFTWARE_TOTAL_OAD


SOFTWARE_FACTORY_OAD = _objects698.SOFTWARE_FACTORY_OAD


SOFTWARE_APPLICATION_OAD = _objects698.SOFTWARE_APPLICATION_OAD


SOFTWARE_VERSION_OADS = _objects698.SOFTWARE_VERSION_OADS


SV_DI_VER = _defs_p645.SV_DI_VER


SV_DI_FAC = _defs_p645.SV_DI_FAC















def sv_digits(v):
    """整片累加和(32 位无符号) → **线上**那 8 个字符(最高位在最前)。

    口径 = `DLT698App.c:8901`(`LHEX_nBCD(buff+9, u32, 4)`) + :8902-8913(逐个 nibble 拆字符)
    + `Platform\\Common.c:100-114`(每轮先写低位那一对)得 `buff` 里的倒序形态, 再由共享尾部
    `Spread_OctString`(`DLT698App.c:15435`)翻正 —— 两次相抵 ⇒ 线上就是 `"%08d" % (u32 % 10**8)`。
    逐条依据见本节头注。⚠ `buff` 里的是它的倒序, 用 `sv_digits_buff`。
    """
    return "%0*d" % (SV_IDS, int(v) % SV_MOD)




def sv_digits_buff(v):
    """整片累加和 → **`buff` 里**那 8 个字符(最低位在最前) = 线上形态的倒序。

    给断点观测用: 停在 `断[A]`(`:8921`)那一刻, 共享尾部的 `Spread_OctString` **还没跑**,
    所以 `buff` 里是这一形态。两个形态各占一半判据, 别混。
    """
    return sv_digits(v)[::-1]




def sv_digits_val(text):
    """**线上**那 8 个字符 → 整数值; 形态不对(长度不符 / 有非数字字符) → None(不猜)。"""
    t = str(text if text is not None else "")
    if len(t) != SV_IDS or any(c not in "0123456789" for c in t):
        return None
    return int(t)




def sv_ascii(data, n):
    """APDU 数据域 → `(正文 n 个字符, 用的是哪种封装)`; 两种都对不上 → `(None, None)`。

    为什么留两种封装: 「数据域 = 1 个长度字节 + n 字符」还是「= 纯 n 字符」, 本站是**第一次观测它**。
    在判据里先假定一种、再拿"对不上"去说固件不对, 那是拿**我的假定**当判据 —— 假定错的时候,
    现象与"固件根本没把版本放进去"长得一模一样(都是对不上)。故两种都认, 并把**实际命中的那一种**
    写进证据; 只有这样, "对不上"才真指向固件。

    ⚠ 两种封装取的是**不同偏移**, 且长度都卡死 ⇒ 判据的证伪力一点没丢: 一个把版本**正序**放进去的
      固件, 在两种封装下都对不上反序串。

    ⚠ **2026-09-17 实跑补第三种**: 本台 698 读回 `FF300500` 的数据域是 `0A 20 <32 字符>`、
    `FF3002/03/04` 是 `0A 08 <8 字符>` —— 前面**多一个 `0A` 类型字节**(698 的八位位组串标),
    两种假定都没认。原先"两种封装"是纯离线推的, 而**第三种只有真跑才看得见**。
    这不是把判据放宽: 长度仍卡死 n, `0A` 与长度两个字节都要对上才认 ⇒ 证伪力不变;
    多认一种只是让"对不上"重新指向固件, 而不是指向**我这边的假定**。
    """
    d = bytes(data if data is not None else b"")
    if len(d) == n + 2 and d[0] == 0x0A and d[1] == n:
        return d[2:2 + n].decode("ascii", "replace"), SV_FORMS[2]
    if len(d) == n + 1 and d[0] == n:
        return d[1:1 + n].decode("ascii", "replace"), SV_FORMS[0]
    if len(d) == n:
        return d.decode("ascii", "replace"), SV_FORMS[1]
    return None, None




def sv_text(ud, n=SV_VER_BYTES):
    """698 读应答 ud → `(正文, 封装)`(数据域取法见 `oad_ud_data`)。"""
    return sv_ascii(oad_ud_data(ud), n)




def sv_digits_of_head(data, n=SV_IDS):
    """一段**更长的**数据的开头 → `(n 个字符, 封装)`; 两种封装都试, 都不成 → `(None, None)`。

    给断点观测用: 停在写入口那一刻读回来的 `buff` 是整个数组, 那 n 个字符只占开头, 到底占 n 还是
    n+1 个字节同样按 `sv_ascii` 的两种封装认。
    """
    d = bytes(data if data is not None else b"")
    for k in (n + 1, n):
        t, f = sv_ascii(d[:k], n)
        if t is not None:
            return t, f
    return None, None




def sv_expected_appsum(out_path=None):
    """离线把**应用区** `[0x4000, 0x80000)` 从 `.out` 铺出来、按固件口径逐字累加。

    → `(值, 被段盖住的字节数, 区间长)`; `.out` 读不到 / 区间非法 → `None`(调用方据此记「没做成」,
    **不在这儿抛** —— 抛出去会把整段打断, 而这只该让 ②a 那一条降级)。

    覆盖计数 == 区间长 时**一个填充字节都用不到** ⇒ 这个值与本台"未编程区读回什么"无关。
    """
    try:
        img, cov = elfsym.image(SV_APP_LO, SV_APP_HI, out=out_path)
    except Exception as exc:
        runlog.emit("text", "   !! 离线重算应用区累加和没做成: %s" % exc, channel='A')
        return None
    return elfsym.wordsum(img), cov, SV_APP_HI - SV_APP_LO




# ---- 三条读路的动作(既作黑盒读数, 也作 `fire_hit` 的触发动作; 各自打印它自己的观察行) ----
def sv_read_698_ver(ser, wait=3.0):
    """帧: 698 读 `0xFF3005`(内部软件版本) → 正文 32 字符或 None。"""
    ud = Meter.attach(ser).exchange(encode_request('read', 0, SOFTWARE_VERSION_OAD), chip='管理芯', timeout=wait)['apdu']
    txt, form = sv_text(ud)
    runlog.emit("text", "   [串口观测] 698 读 %s(内部软件版本): %s"
          % (SOFTWARE_VERSION_OAD, ("「%s」(封装=%s)" % (txt, form)) if txt is not None
             else "没读回/形态对不上两种封装(数据域 %dB)" % len(oad_ud_data(ud))), channel='A')
    return txt




def sv_read_698_ids(ser, oad, wait=3.0):
    """帧: 698 读某一个程序集成标识 OAD(8 位数字串) → 那 8 个字符或 None。"""
    nm = dict(SOFTWARE_VERSION_OADS).get(oad, oad)
    ud = Meter.attach(ser).exchange(encode_request('read', 0, oad), chip='管理芯', timeout=wait)['apdu']
    txt, form = sv_text(ud, SV_IDS)
    runlog.emit("text", "   [串口观测] 698 读 %s(程序集成标识·%s): %s"
          % (oad, nm, ("「%s」(封装=%s)" % (txt, form)) if txt is not None
             else "没读回/形态对不上两种封装(数据域 %dB)" % len(oad_ud_data(ud))), channel='A')
    return txt




def sv_read_645_ver(ser, wait=3.0):
    """帧: 645 读版本 DI `04CC0000`(顺序拷贝那一支) → 数据域; 前 32B 应是**正序**发布标识。"""
    val = read_param_di(ser, SV_DI_VER, wait=wait,
                        head="读版本 DI %s" % SV_DI_VER)
    runlog.emit("text", "   [串口观测] 645 读 DI %s: %s"
          % (SV_DI_VER, ("数据域 %dB, 前 %dB=「%s」"
                         % (len(val), SV_VER_BYTES,
                            bytes(val[:SV_VER_BYTES]).decode("ascii", "replace"))) if val
             else "没读回"), channel='A')
    return val




def sv_read_645_fac(ser, wait=3.0):
    """帧: 645 厂内标定读版本 DI `E1000000`(拷贝后**反序**那一支) → 数据域; 应是反序发布标识。"""
    val = read_param_di(ser, SV_DI_FAC, wait=wait,
                        head="厂内标定读版本 DI %s" % SV_DI_FAC)
    runlog.emit("text", "   [串口观测] 645 厂内标定读 DI %s: %s"
          % (SV_DI_FAC, ("数据域 %dB=「%s」"
                         % (len(val), bytes(val[:SV_VER_BYTES]).decode("ascii", "replace"))) if val
             else "没读回"), channel='A')
    return val




def softver_criteria():
    """16-2 的**预设条目**。测试**前**定死。

    拆分说明(每条都答得出 falsify, 见 `softver_roundtrip` 内各 `add` 的 falsify):
      · ① 拆成 ①a/①b/①c —— 三条读路是**三段互不相干的代码**, 且两条 645 的字节序相反。
        合成一条的话, 一个"698 那条反序对了、两条 645 路整段不通"的固件照样记「满足」。
      · ② 拆成 ②a/②b/②c —— ②a(应用区)与 ②c(三段分区自洽)本台证得了, ②b(整片/出厂区)证不了。
        合成一条会让「证不了」吞掉「证得了」。
      · ③(升级校验拒包)/④(签名核对)= **声明不可证**, 理由逐条写在下面 —— 声明出来,
        「忘了测」与「知道证不了」才分得开(`common/judge.py` 的立身之本之一)。
    """
    return {
        "①a": "698 读 0xFF3005(内部软件版本)读回的正文 = 本机发布标识的**正序**"
               "(`RevCopy_Data` 先把 32B 倒着拷进 buff —— DLT698App.c:8916, `pDest[i] = pSour[len-1-i]`, "
               "Platform/Common.c:306-313; 共享尾部的 `Spread_OctString` 出线上时又倒一次 —— "
               "DLT698App.c:15435, 两次相抵); 断点侧停在写入口之后时 buff 里仍是那 32B 的**反序**",
        "①b": "645 读版本 DI 04CC0000 的数据域**前 32B** = 本机发布标识的**正序**"
               "(`Copy_Data`, DLT645App.c:6187-6191), 其后紧跟 sizeof(TAB_MeterSty) 字节表型结构",
        "①c": "645 厂内标定读版本 DI E1000000 的数据域 = 发布标识的**反序**"
               "(`memcpy` + `Reverse_Data`, DLT645App.c:840-844; 选择子 0xE1000000, Metering.h:323)",
        "②a": "应用区程序集成标识 0xFF3004 的读回值 == **我们自己**按固件口径(逐 32 位小端字相加、"
               "截 32 位、取低 8 位十进制)从 `.out` 的 [0x4000, 0x80000) 重算出的那 8 个字符 —— "
               "该区间被 PT_LOAD 段 100% 盖住 ⇒ 与『未编程区读回什么』无关"
               "(口径逐个有出处: 累加 DLT698App.c:8895-8900 `u32 += *(INT32U*)` 天然 LE 且自然回绕; "
               "`LHEX_nBCD` Platform/Common.c:100-114 每轮先写**最低那一对**十进制位、低半字节是个位; "
               "拆字符 DLT698App.c:8902-8913 偶 i 取低半字节 ⇒ buff 里**最低位排在最前**, "
               "而出线上时 `Spread_OctString` DLT698App.c:15435 把它翻正 ⇒ **线上最高位排在最前**); "
               "断点侧停在写入口之后读 buff 时, 比的是它的**倒序**",

        "②b": {"text": "整片(0xFF3002)/出厂区(0xFF3003)的读回值 == 离线重算值",
               "unprovable": "这两段含 boot 区 [0, 0x4000), 而 boot 是另一个 IAR 工程"
                             "(EZ315-FM33A0610EV-Boot), 它的 .out 不在本卡带的固件声明里"
                             "(project/ez315_fm33a0610.meta.json 的 firmware 块只声明并指纹 APP 一个镜像)"
                             "⇒ 那两段没有可信的离线对照值。要证须二选一: ①把 boot 镜像也写进卡带声明并指纹"
                             "(改 project/, 且要先有那份 .out 的权威出处); ②用 AA80 直读把 [0, 0x4000) "
                             "读回来自己铺(boot 区 16KB ≈ 128 帧) —— 那证的是『表内两份读数自洽』, "
                             "不是『与镜像一致』, 两条不等价"},
        "②c": "三段分区自洽: 0xFF3002 == (0xFF3003 + 0xFF3004) mod 10^8(只用读回值, 不依赖离线镜像) —— "
               "⚠ 不成立时**不判失败**: 某一支的原始和若发生 2^32 回绕, 取低 8 位后这个关系照样不成立, "
               "而本台分辨不了回绕 ⇒ 记「未证」",
        "③": {"text": "升级校验拒掉 CRC 不符 / 版本不符的包(Check_Upgrade_Firmware 返回"
                      " Integrity_Check_Error / Software_Version_Mismatch)",
              "unprovable": "唯一的触发点是 TaskComm.c:1436 —— 整包 648 下载**跑完之后**。本库有意不做 "
                            "648 下载(没有组包能力), 而『篡改升级包』更在库的能力之外 ⇒ 帧通道到不了那个"
                            "函数。要证须真走一次整包下载, 并分别造 CRC 不符/版本不符两种包 —— "
                            "那是台面与厂商工具的事, 不是本仓能造的"},
        "④": {"text": "电子签名核对(不符则拒)",
              "unprovable": "源码那一支是空的(`DLT698App.c:17603` 只有注释、无代码), 与 16-2 的"
                            "『可达性』栏原文一致(『数字签名核对=未实现, 不测』)⇒ 没有可证的对象。"
                            "**这不是『本台证不了』, 是固件里没有这一段** —— 哪天厂商补上实现, "
                            "本条要改回可证并重建"},
    }




def softver_roundtrip(ser, wb=None, wb_waived=False, wait=3.0, out_path=None,
                      bp_698=None, vars_698=(), bp_645=None, vars_645=(),
                      bp_fac=None, vars_fac=()):
    """**16-2 软件比对**的判过积木: 三条读路 + 三段集成标识 + 离线重算的对照。

    两种观测都在本函数里配好(与其余子项同构):
      · 串口观测 —— 读数本身(『读值 = 本机发布标识』只有这条路量得出来);
      · 断点观测 —— 停在固件**把字节放进应答之前**那一刻读 `buff` / `pFrame` / `pu8Frame`,
        证明"这一支真被执行"且"放进去的就是那个值"(指令路径 + 内容, 见 CLAUDE.md ⑥ 的 6.2/6.3)。

    `wb` = `{"fire": partial(GD.fire_hit, g)}`; 没会话时传 None —— 白盒那几条记「没做成」,
    串口那几条**照跑**(降级只降白盒, 见 CLAUDE.md 的"两种观测")。

    ⚠ **为什么黑盒重新发一次、而不是从 `fire_hit` 的返回里取**: `fire_hit` 交回来的记录里
      **没有触发动作的返回值** —— `record()` 按"命中没有"定 `ok` 就把 `result` 丢了(见它自己的 ⚠),
      而本子项的判据恰恰是**值**。让动作把值塞进一个共享 dict 也能办到, 但那等于把库的返回结构
      当管道用; 读一次便宜, 且黑盒那一次本来也不依赖断点。两次都是只读 GET, 不改表状态。

    ⚠ **断点侧读的是哪一半, 逐断点写清**(过"这一条证据声称了什么"这一关):
      · 断[A](`:8921`)—— `buff` 是 `INT8U[]`, 读回**内容** ⇒ ①a/②a 的白盒那一半比的是字节。
      · 断[B](`:6190`)/断[C](`:843`)—— `pFrame`/`pu8Frame` 在 `$r4` 里是**指针**, 本库的读名口
        只收**普通变量名**(见 `scripts/_check_anchors.py`), 读不了 `pFrame[0]` 那种表达式
        ⇒ 这两条白盒只给**指令路径**(停在这一支的写入口之后), **不声称读到内容**;
        内容那一半由同一条判据的串口观测(和 ①a 的白盒)给。这与 5-5 `pOper` 的先例同规矩。

    返回 `(recs, why, scope)`。
    """
    recs, why = [], []
    fire = (wb or {}).get("fire")

    def add(name, ok, detail, crit=None, obs=judge.SERIAL, falsify=None):
        recs.append(rec(name, ok, detail, crit=crit, obs=obs, falsify=falsify))

    def bp_txt(bp):
        return breakpoint.text(bp) if bp else "(未给断点)"

    def hit_vars(r):
        """`fire_hit` 的记录 → `(命中没有, 停住时读到的量)`。记录为 None = 没会话/断点没下上。"""
        return (r or {}).get("ok") is True, dict((r or {}).get("vars") or {})

    runlog.emit("text", "\n== 16-2 软件要求 · 软件比对 ==", channel='A')
    runlog.emit("text", "   本机发布标识(K_SoftVersion, %dB): %s" % (SV_VER_BYTES, SV_ID), channel='A')
    runlog.emit("text", "   期望形态: 正序「%s」/ 反序「%s」" % (SV_ID, SV_ID_REV.decode("ascii")), channel='A')

    # ---- 进厂内: **读**这条路的前置(5-3 实踩过"读记录也受安全判定管"; 645 厂内标定那条更是明文) ----
    app_ops.decoded(Meter.attach(ser).enter_factory())
    if wb_waived:
        why.append("用户指定只做串口观测 ⇒ 白盒那几条记『没做成』(不是固件不对)")

    # ---- 离线那一半: 应用区累加和按固件口径重算一遍(给 ②a 当对照值) ----
    exp = sv_expected_appsum(out_path)
    exp_val = exp_digits = None
    if exp is None:
        why.append("离线按 .out 重算应用区累加和没做成 ⇒ 判据②a 没有对照值")
    else:
        exp_val, cov, span = exp
        exp_digits = sv_digits(exp_val)
        runlog.emit("text", "   [离线] 应用区 [%#x, %#x) 逐 32 位小端字相加 = %#010x → 固件口径应报「%s」"
              " (覆盖 %d/%d 字节%s)"
              % (SV_APP_LO, SV_APP_HI, exp_val, exp_digits, cov, span,
                 ", 一个填充字节都用不到 ⇒ 与未编程区读回什么无关" if cov == span
                 else " !! 没铺满 —— 填充假设会改这个值"), channel='A')

    # ================= ①a 698 读 0xFF3005(线上正序 / buff 反序那一支) =================
    txt = sv_read_698_ver(ser, wait=wait)
    add("①a 698 读 %s = 发布标识(线上正序)" % SOFTWARE_VERSION_OAD,
        None if txt is None else (txt == SV_ID),
        ("读回「%s」⇔ 期望正序「%s」" % (txt, SV_ID)) if txt is not None
        else "%s 没读回, 或数据域长度对不上两种封装 ⇒ 这一路本次无证据" % SOFTWARE_VERSION_OAD,
        crit="①a", obs=judge.SERIAL,
        falsify="那一支漏掉 `RevCopy_Data` 或 `Spread_OctString` 少翻一次(线上成反序)/读的是别的对象/"
                "长度不是 32 ⇒ 读回不是正序发布标识")

    if fire is None:
        add("①a 断[A] %s 停住时 buff 已是反序串" % bp_txt(bp_698), None,
            "未做: 本次无调试会话(降级只降白盒, 串口那一条照跑)",
            crit="①a", obs=judge.DEBUG,
            falsify="buff 里是正序串/别的 32 字节 ⇒ RevCopy_Data 没反序, 或读的不是 TAB_SoftVer")
    else:
        r = fire(bp_698, lambda: sv_read_698_ver(ser, wait=wait),
                 label="断[A] 698 读 %s 停 %s 读 buff" % (SOFTWARE_VERSION_OAD, bp_txt(bp_698)),
                 vars=tuple(vars_698), timeout=wait + 20.0, crit="①a",
                 falsify="固件读版本不走 :8921 那一支(共享尾部)⇒ 断点不停")
        if r is not None:
            recs.append(r)
        hit, vv = hit_vars(r)
        b = bytes(gdb_bytes(vv.get("buff")))
        add("①a 断[A] %s 停住时 buff 已是反序串" % bp_txt(bp_698),
            (b[:SV_VER_BYTES] == SV_ID_REV) if hit else None,
            ("停住读到 buff[0:%d]=%s (`sch`=%s —— 那是停在哪一号对象的痕迹, 见脚本 VARS_698 注)"
             % (SV_VER_BYTES, b[:SV_VER_BYTES].hex(" ").upper(), vv.get("sch", "(读不到)"))) if hit
            else "断[A] 没命中/没下上 ⇒ 白盒这一半本次没做成(≠固件不对)",
            crit="①a", obs=judge.DEBUG,
            falsify="buff 里是正序串/别的 32 字节 ⇒ RevCopy_Data 没反序, 或读的不是 TAB_SoftVer")

    # ================= ①b 645 读版本(0xCC0000, 正序那一支) =================
    val = sv_read_645_ver(ser, wait=wait)
    got_b = bytes(val[:SV_VER_BYTES]) if val else None
    add("①b 645 读 %s 前 %dB = 发布标识(正序)" % (SV_DI_VER, SV_VER_BYTES),
        None if got_b is None else (got_b == SV_ID_B),
        ("数据域 %dB: 前 %dB=「%s」⇔ 期望正序「%s」; 其后 %dB = 表型结构"
         % (len(val), SV_VER_BYTES, got_b.decode("ascii", "replace"), SV_ID,
            len(val) - SV_VER_BYTES)) if got_b is not None
        else "645 读版本没应答/数据域不足 %dB ⇒ 这一路本次无证据" % SV_VER_BYTES,
        crit="①b", obs=judge.SERIAL,
        falsify="那一支若改成 RevCopy_Data(反序)/读的是别的 DI ⇒ 前 32B 不是正序发布标识")

    if fire is None:
        add("①b 断[B] %s 645 读版本那一支真被执行" % bp_txt(bp_645), None,
            "未做: 本次无调试会话", crit="①b", obs=judge.DEBUG,
            falsify="读版本走别的分支或提前返回 ⇒ 不停在那一行")
    else:
        r = fire(bp_645, lambda: sv_read_645_ver(ser, wait=wait),
                 label="断[B] 645 读 %s 停 %s" % (SV_DI_VER, bp_txt(bp_645)),
                 vars=tuple(vars_645), timeout=wait + 20.0, crit="①b",
                 falsify="645 读版本不经过 :6190(两处 Copy_Data 之后)⇒ 断点不停")
        if r is not None:
            recs.append(r)
        hit, vv = hit_vars(r)
        add("①b 断[B] %s 645 读版本那一支真被执行(白盒只给指令路径, 见 roundtrip 头注)" % bp_txt(bp_645),
            True if hit else None,
            ("停住读到 pFrame=%s" % vv.get("pFrame", "(读不到)")) if hit
            else "断[B] 没命中/没下上 ⇒ 本次没做成",
            crit="①b", obs=judge.DEBUG,
            falsify="读版本走别的分支(如 CMD_ReadData02)/提前返回 ⇒ 不停在 :6190")

    # ================= ①c 645 厂内标定读版本(0xE1000000, 反序那一支) =================
    fac = sv_read_645_fac(ser, wait=wait)
    got_c = bytes(fac[:SV_VER_BYTES]) if fac else None
    add("①c 645 厂内标定读 %s = 发布标识(反序)" % SV_DI_FAC,
        None if got_c is None else (got_c == SV_ID_REV),
        ("数据域 %dB=「%s」⇔ 期望反序「%s」"
         % (len(fac), got_c.decode("ascii", "replace"), SV_ID_REV.decode("ascii"))) if got_c is not None
        else "645 厂内标定读版本没应答/数据域不足 %dB ⇒ 这一路本次无证据" % SV_VER_BYTES,
        crit="①c", obs=judge.SERIAL,
        falsify="那一支若漏掉 Reverse_Data(不反序)⇒ 读回是正序发布标识")

    if fire is None:
        add("①c 断[C] %s 645 厂内标定读版本那一支真被执行" % bp_txt(bp_fac), None,
            "未做: 本次无调试会话", crit="①c", obs=judge.DEBUG,
            falsify="厂内标定读版本走别的分支或提前返回 ⇒ 不停在那一行")
    else:
        r = fire(bp_fac, lambda: sv_read_645_fac(ser, wait=wait),
                 label="断[C] 645 厂内标定读 %s 停 %s" % (SV_DI_FAC, bp_txt(bp_fac)),
                 vars=tuple(vars_fac), timeout=wait + 20.0, crit="①c",
                 falsify="厂内标定读版本不经过 :843(memcpy + Reverse_Data 之后)⇒ 断点不停")
        if r is not None:
            recs.append(r)
        hit, vv = hit_vars(r)
        add("①c 断[C] %s 645 厂内标定读版本那一支真被执行(白盒只给指令路径)" % bp_txt(bp_fac),
            True if hit else None,
            ("停住读到 pu8Frame=%s" % vv.get("pu8Frame", "(读不到)")) if hit
            else "断[C] 没命中/没下上 ⇒ 本次没做成",
            crit="①c", obs=judge.DEBUG,
            falsify="厂内标定读版本走别的分支/提前返回 ⇒ 不停在 :843")

    # ================= ②a / ②c 三段程序集成标识 =================
    ids = {}
    for oad, _nm in SOFTWARE_VERSION_OADS:
        ids[oad] = sv_read_698_ids(ser, oad, wait=wait)

    got_app = ids.get(SOFTWARE_APPLICATION_OAD)
    add("②a 应用区 %s 的读回值 == 离线重算(线上 = 最高位在前)" % SOFTWARE_APPLICATION_OAD,
        None if (got_app is None or exp_digits is None) else (got_app == exp_digits),
        ("读回「%s」⇔ 离线重算 %#010x → 固件口径「%s」(线上 = 低 8 位十进制本身)" % (got_app, exp_val, exp_digits))
        if (got_app is not None and exp_digits is not None)
        else ("应用区没读回" if got_app is None else "离线重算没做成") + " ⇒ 本次没做成",
        crit="②a", obs=judge.SERIAL,
        falsify="固件改用别的累加口径(逐字节/大端字)/区间端点错/不截 32 位/少翻一次 ⇒ 对不上重算值")

    if fire is None:
        add("②a 断[A] %s 停住时 buff 开头就是那 %d 个字符" % (bp_txt(bp_698), SV_IDS), None,
            "未做: 本次无调试会话", crit="②a", obs=judge.DEBUG,
            falsify="buff 里的字符与离线重算不符 ⇒ 固件算的不是这个口径")
    else:
        r = fire(bp_698, lambda: sv_read_698_ids(ser, SOFTWARE_APPLICATION_OAD, wait=wait),
                 label="断[A] 698 读 %s 停 %s 读 buff" % (SOFTWARE_APPLICATION_OAD, bp_txt(bp_698)),
                 vars=tuple(vars_698), timeout=wait + 20.0, crit="②a",
                 falsify="应用区那一支不经过 :8921(共享尾部)⇒ 断点不停")
        if r is not None:
            recs.append(r)
        hit, vv = hit_vars(r)
        b = bytes(gdb_bytes(vv.get("buff")))
        wb_txt, wb_form = sv_digits_of_head(b)
        wb_exp = None if exp_val is None else sv_digits_buff(exp_val)
        add("②a 断[A] %s 停住时 buff 开头就是那 %d 个字符(最低位在前)" % (bp_txt(bp_698), SV_IDS),
            (wb_txt == wb_exp) if (hit and wb_txt is not None and wb_exp is not None) else None,
            ("停住读到 buff 开头「%s」(封装=%s, `sch`=%s)⇔ 离线重算的 buff 形态「%s」"
             % (wb_txt, wb_form, vv.get("sch", "(读不到)"), wb_exp))
            if (hit and wb_txt is not None and wb_exp is not None)
            else ("停住读到 buff 前 8B=%s, 但形态对不上两种封装" % b[:SV_IDS].hex(" ").upper()) if hit
            else "断[A] 没命中/没下上 ⇒ 白盒这一半本次没做成",
            crit="②a", obs=judge.DEBUG,
            falsify="buff 里的字符与离线重算的倒序形态不符 ⇒ 固件算的不是这个口径")

    v2 = sv_digits_val(ids.get(SOFTWARE_TOTAL_OAD))
    v3 = sv_digits_val(ids.get(SOFTWARE_FACTORY_OAD))
    v4 = sv_digits_val(got_app)
    nm_c = "②c 三段分区自洽: %s == (%s + %s) mod 10^8" % (SOFTWARE_TOTAL_OAD, SOFTWARE_FACTORY_OAD, SOFTWARE_APPLICATION_OAD)
    if None in (v2, v3, v4):
        add(nm_c, None, "三条标识没读全(有没读回或形态对不上的)⇒ 本次没做成",
            crit="②c", obs=judge.SERIAL,
            falsify="三段不是同一分区/同一口径 ⇒ 关系不成立")
    else:
        rel = (v2 == (v3 + v4) % SV_MOD)
        add(nm_c, True if rel else None,
            ("%d == (%d + %d) mod 10^8 = %d ✓" % (v2, v3, v4, (v3 + v4) % SV_MOD)) if rel
            else ("%d != (%d + %d) mod 10^8 = %d —— **不判失败**: 某一支原始和若发生 2^32 回绕, "
                  "取低 8 位后关系照样不成立, 本台分辨不了 ⇒ 记未证" % (v2, v3, v4, (v3 + v4) % SV_MOD)),
            crit="②c", obs=judge.SERIAL,
            falsify="三段不是同一分区/同一口径(如 02 用了别的区间)⇒ 关系不成立")

    if not [r for r in recs if r.get("crit")]:
        why.append("一条判据证据都没产生")
    return recs, why, "ok"
