"""模组清单、版本与对象目录。"""
from application.result import recorded
from application import objects as _objects698
from application.operations import operation
from meterlib import p698

@recorded
def read_modules(meter, logic=0, *, base=None, timeout=3.0, quiet=False):
    """按规范字段解析4031列表；结构异常保留原始Data和诊断。"""
    return operation(meter, 'read', _objects698.OAD_MODULES,
                     chip=meter.logical_address(logic, base), timeout=timeout,
                     quiet=quiet, decoder=_decode_modules)

@recorded
def read_module_versions(meter, logic=0, *, base=None, timeout=3.0, quiet=False):
    """读取4031属性3的版本列表；自身版本4300属性3由通用GET读取。"""
    return operation(meter, 'read', _objects698.OAD_MODULE_VERSIONS,
                     chip=meter.logical_address(logic, base), timeout=timeout,
                     quiet=quiet, decoder=_decode_module_versions)

@recorded
def read_module_objects(meter, logic, *, base=None, timeout=3.0, quiet=False):
    """读取目标逻辑地址的4400对象列表，保留原始类型和权限字段。"""
    return operation(meter, 'read', _objects698.OAD_MODULE_OBJECTS,
                     chip=meter.logical_address(logic, base), timeout=timeout,
                     quiet=quiet, decoder=_decode_module_objects)

def _decode_modules(address, raw, diagnostics):
    """Q/ND 10902 41-2023表24的4031属性2；不推断缺失字段。"""
    if raw[0] != p698.D_Array:
        raise p698.ProtocolError('模组列表应为array')
    result = []
    for index, item in enumerate(raw[1]):
        if item[0] != p698.D_Struct or len(item[1]) not in (4, 5):
            raise p698.ProtocolError(f'模组[{index}]应为4或5字段structure')
        fields = item[1]
        tags = (p698.D_VisibleString, p698.D_Unsigned, p698.D_BitString, p698.D_OctetString)
        if tuple(field[0] for field in fields[:4]) != tags:
            raise p698.ProtocolError(f'模组[{index}]字段类型不符合4031属性2定义')
        if fields[2][1][0] != 16 or len(fields[3][1]) != 8:
            raise p698.ProtocolError(f'模组[{index}]类别应为16位，序列号应为8字节')
        port = fields[4] if len(fields) == 5 else None
        if port is not None and port[0] not in (p698.D_NULL, p698.D_OAD):
            raise p698.ProtocolError(f'模组[{index}]可选通信端口应为OAD或null')
        result.append(dict(description=fields[0][1], logic=fields[1][1],
                           category=fields[2][1], serial=fields[3][1], port=port))
    return result

def _decode_module_versions(address, raw, diagnostics):
    """Q/ND 10902 41-2023表24；保留重复地址，长度异常附诊断。"""
    if raw[0] != p698.D_Array:
        raise p698.ProtocolError('模组版本列表应为array')
    keys = ('logic', 'manufacturer', 'software', 'software_date',
            'hardware', 'hardware_date', 'extension')
    limits = ((4, 4), (0, 16), (6, 6), (0, 16), (6, 6), (0, 16))
    result = []
    for index, item in enumerate(raw[1]):
        if item[0] != p698.D_Struct or len(item[1]) != 7:
            raise p698.ProtocolError(f'模组版本[{index}]应为7字段structure')
        fields = item[1]
        if fields[0][0] != p698.D_Unsigned or any(
                tag != p698.D_VisibleString for tag, value in fields[1:]):
            raise p698.ProtocolError(f'模组版本[{index}]字段类型错误')
        row = dict(zip(keys, (value for tag, value in fields)))
        for key, (low, high) in zip(keys[1:], limits):
            if not low <= len(row[key]) <= high:
                diagnostics.append(dict(kind='length', index=index, field=key,
                                        message=f'{key}长度应为{low}..{high}'))
        result.append(row)
    return result

def _decode_module_objects(address, raw, diagnostics):
    """应用连接类属性2：OI、属性访问权限和方法访问权限；未知枚举保留。"""
    def fields(item, tags, label):
        if item[0] != p698.D_Struct or tuple(x[0] for x in item[1]) != tags:
            raise p698.ProtocolError(f'{label}结构或字段类型错误')
        return [x[1] for x in item[1]]

    if raw[0] != p698.D_Array:
        raise p698.ProtocolError('对象列表应为array')
    result = []
    for index, item in enumerate(raw[1]):
        oi, permissions = fields(item, (p698.D_OI, p698.D_Struct), f'对象[{index}]')
        attrs, methods = fields((p698.D_Struct, permissions),
                                (p698.D_Array, p698.D_Array), f'对象[{index}]访问权限')
        attributes, actions = [], []
        for attribute in attrs:
            number, access = fields(attribute, (p698.D_Unsigned, p698.D_Enum), '属性权限')
            attributes.append(dict(id=number, access=access))
            if access not in (0, 1, 2, 3):
                diagnostics.append(dict(kind='enum', index=index, attribute=number,
                                        message=f'未知属性访问权限{access}'))
        for method in methods:
            number, access = fields(method, (p698.D_Unsigned, p698.D_Bool), '方法权限')
            actions.append(dict(id=number, access=access))
        result.append(dict(oi=oi, attributes=attributes, methods=actions))
    return result
