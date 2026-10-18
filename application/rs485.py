# -*- coding: utf-8 -*-
"""RS485端口配置；协议编码复用p698，事务证据使用operations。"""
from application.result import recorded
from application import objects as _objects698
from application.operations import operation
from meterlib import p698


def port_oad(index):
    """组合1..255号端口OAD；全部端口通过read_ports(index=0)读取。"""
    if type(index) is not int or not 1 <= index <= 255:
        raise ValueError('RS485端口序号应为1..255整数')
    return p698.compose_oad(int(_objects698.OAD_RS485_PORT[:4], 16), 2, index)


def _decode_rs485(address, raw, diagnostics):
    def port(item):
        if item == (p698.D_NULL, None):
            return None
        if (item[0] != p698.D_Struct or len(item[1]) != 3 or
                tuple(field[0] for field in item[1]) !=
                (p698.D_VisibleString, p698.D_COMDCB, p698.D_Enum)):
            raise p698.ProtocolError('RS485端口应为描述符、COMDCB、端口功能的structure')
        fields = item[1]
        p698.make_comdcb(*fields[1][1])
        return dict(description=fields[0][1], comdcb=fields[1][1], function=fields[2][1])
    if address == _objects698.OAD_RS485_PORTS:
        if raw[0] != p698.D_Array:
            raise p698.ProtocolError('RS485端口列表应为array')
        return [port(item) for item in raw[1]]
    return port(raw)


@recorded
def read_ports(meter, *, index=0, chip='管理芯', timeout=3.0, quiet=False):
    """读取全部或指定RS485端口；保持null、DAR、原帧和结构错误。"""
    address = _objects698.OAD_RS485_PORTS if type(index) is int and index == 0 else port_oad(index)
    return operation(meter, 'read', address, chip=chip, timeout=timeout,
                     quiet=quiet, decoder=_decode_rs485)


@recorded
def write_port(meter, index, comdcb, function, *, chip='管理芯',
                     timeout=3.0, quiet=False, timetag=None):
    """方法127配置一次；不改PC串口，不隐式读回或重发。"""
    port = port_oad(index)
    if type(function) is not int or function not in (0, 1, 2, 3):
        raise ValueError('端口功能使用0正常、1上行、2下行、3停用')
    value = (p698.D_Struct, [(p698.D_OAD, port),
             (p698.D_COMDCB, p698.make_comdcb(*comdcb)), (p698.D_Enum, function)])
    return operation(meter, 'action', _objects698.OMD_RS485_CONFIGURE_PORT, value,
                     chip=chip, timeout=timeout, quiet=quiet, timetag=timetag)


