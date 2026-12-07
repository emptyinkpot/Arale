"""报文字节类型与协议标识；组帧时附带协议。"""

PROTO_645 = "645"
PROTO_698 = "698"
PROTO_AA80 = "AA80"          # AA80 走 645 封装直读管理芯 RAM, 是**本表私有**的一族, 单列一格
PROTOS = (PROTO_645, PROTO_698, PROTO_AA80)


class Frame(bytes):
    """带协议标识的报文字节；组帧时设置 proto，日志从帧上读取该标识。

    保留 bytes 的串口写入、长度和十六进制转换行为。切片返回普通 bytes。
    proto 接受 PROTOS 中的值；空串表示未标明协议。
    """
    proto = ""

    def __new__(cls, raw, proto=""):
        if proto and proto not in PROTOS:
            raise ValueError(
                "Frame 的协议只认词表 %r 里的值, 实为 %r —— 别自造第三种写法" % (PROTOS, proto))
        self = super().__new__(cls, raw)
        self.proto = proto
        return self
