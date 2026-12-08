"""只读实表能力探明服务：不进厂内、不修改参数，实时扫描冻结/费率/事件/端口/模组画像。"""
from datetime import datetime
import time
from application import (
    bluetooth,
    events,
    freezes,
    meter as meter_ops,
    modules,
    objects,
    operations as op,
    plc,
    rs485,
)
from application.result import recorded
from common import runlog

CORE_EVENT_CODES = (
    objects.EVENT_CODE_OVER_CURRENT,
    objects.EVENT_CODE_PROGRAMMING,
    objects.EVENT_CODE_METER_CLEAR,
    objects.EVENT_CODE_EVENT_CLEAR,
    objects.EVENT_CODE_RELAY_OFF,
    objects.EVENT_CODE_RELAY_ON,
    objects.EVENT_CODE_RELAY_MALFUNCTION,
    objects.EVENT_CODE_NEUTRAL_CURRENT,
)

BLE_OBJECTS = (
    ('F20B0200', 'modules', bluetooth.read_modules),
    ('F20B0400', 'slaves', bluetooth.read_slaves),
    ('F20B0500', 'connections', bluetooth.read_connections),
    ('F20B0600', 'parameters', bluetooth.read_parameters),
    ('F20B0700', 'locks', bluetooth.read_locks),
)


def _safe_call(func):
    try:
        return func()
    except Exception as exc:
        return {'response_choice': None, 'dar': None, 'decoded': None,
                'error': {'type': type(exc).__name__, 'message': str(exc)}}


def _is_ok(res):
    return isinstance(res, dict) and res.get('response_choice') == 'Data' and not res.get('error')


def _dar_of(res):
    return res.get('dar') if isinstance(res, dict) else None


def _err_of(res):
    if not isinstance(res, dict):
        return None
    err = res.get('error')
    if isinstance(err, dict):
        return err.get('message') or err.get('type')
    return str(err) if err else None


@recorded
def probe_meter_capabilities(meter, *, timeout=1.8, quiet=True):
    """纯只读探明当前实表的双芯、费率、冻结配置、事件支持度及端口模组画像。"""
    t0 = time.monotonic()
    runlog.step('实表能力只读探明', '开始扫描双芯/费率/冻结/事件/端口')
    profile = {
        'probed_at': datetime.now().strftime('%H:%M:%S'),
        'port': getattr(getattr(meter, 'ser', None), 'port', None),
        'comm_address': None,
        'manage_clock': None,
        'meter_clock': None,
        'meter_chip_reachable': False,
        'rates': {},
        'freezes': {},
        'events': {},
        'ports': {},
        'bluetooth': {},
        'modules': {'supported': False, 'dar': None, 'count': 0, 'logics': []},
        'object_directory': {'supported': False, 'dar': None, 'oi_count': 0, 'ois': []},
        'elapsed': 0.0,
    }
    steps = []

    addr_res = _safe_call(lambda: op.operation(meter, 'read', objects.OAD_COMMUNICATION_ADDRESS, timeout=timeout, quiet=quiet))
    steps.append(addr_res)
    if _is_ok(addr_res):
        raw_addr = addr_res.get('decoded')
        profile['comm_address'] = raw_addr.hex().upper() if isinstance(raw_addr, (bytes, bytearray)) else str(raw_addr)

    m_clk = _safe_call(lambda: meter_ops.read_clock(meter, chip='管理芯', timeout=timeout, quiet=quiet))
    steps.append(m_clk)
    if _is_ok(m_clk):
        profile['manage_clock'] = m_clk.get('decoded')

    s_clk = _safe_call(lambda: meter_ops.read_clock(meter, chip='计量芯', timeout=timeout, quiet=quiet))
    steps.append(s_clk)
    if _is_ok(s_clk):
        profile['meter_clock'] = s_clk.get('decoded')
        profile['meter_chip_reachable'] = True

    rate_keys = (
        ('zone_count', objects.OAD_ZONE_COUNT),
        ('day_table_count', objects.OAD_DAY_TABLE_COUNT),
        ('day_period_count', objects.OAD_DAY_PERIOD_COUNT),
        ('rate_count', objects.OAD_RATE_COUNT),
        ('holiday_count', objects.OAD_HOLIDAY_COUNT),
    )
    for key, oad in rate_keys:
        res = _safe_call(lambda o=oad: op.operation(meter, 'read', o, timeout=timeout, quiet=quiet))
        steps.append(res)
        ok = _is_ok(res)
        profile['rates'][key] = {
            'oad': oad,
            'supported': ok,
            'value': res.get('decoded') if ok else None,
            'dar': _dar_of(res),
        }

    for sub in objects.FREEZE_SUBCLASSES:
        code = f'50{sub:02X}'
        res = _safe_call(lambda s=sub: freezes.read_config(meter, s, chip='管理芯', timeout=timeout, quiet=quiet))
        steps.append(res)
        ok = _is_ok(res)
        entries = res.get('decoded') if (ok and isinstance(res.get('decoded'), list)) else []
        oads = [e[1] for e in entries if isinstance(e, (list, tuple)) and len(e) == 3]
        depths = [e[2] for e in entries if isinstance(e, (list, tuple)) and len(e) == 3]
        periods = [e[0] for e in entries if isinstance(e, (list, tuple)) and len(e) == 3]
        profile['freezes'][code] = {
            'subclass': sub,
            'name': objects.FREEZE_SUBCLASS_NAME.get(sub, code),
            'config_oad': f'{code}0300',
            'record_oad': f'{code}0200',
            'supported': ok,
            'dar': _dar_of(res),
            'error': _err_of(res),
            'count': len(entries),
            'oads': oads,
            'max_depth': max(depths) if depths else None,
            'periods': sorted(set(periods)),
            'entries': [{'period': e[0], 'oad': e[1], 'depth': e[2]} for e in entries if isinstance(e, (list, tuple)) and len(e) == 3],
        }

    for ev_code in CORE_EVENT_CODES:
        oi = f'30{ev_code:02X}'
        res = _safe_call(lambda c=ev_code: events.read_event_count(meter, c, timeout=timeout, quiet=quiet))
        steps.append(res)
        ok = _is_ok(res)
        profile['events'][oi] = {
            'code': ev_code,
            'name': objects.EVENT_CODE_NAME.get(ev_code, oi),
            'supported': ok,
            'count': res.get('decoded') if ok else None,
            'dar': _dar_of(res),
            'error': _err_of(res),
        }

    rs_res = _safe_call(lambda: rs485.read_ports(meter, timeout=timeout, quiet=quiet))
    steps.append(rs_res)
    rs_dec = rs_res.get('decoded') if _is_ok(rs_res) else None
    profile['ports']['rs485'] = {
        'oad': objects.OAD_RS485_PORTS,
        'supported': _is_ok(rs_res),
        'count': len(rs_dec) if isinstance(rs_dec, list) else (1 if rs_dec is not None else 0),
        'dar': _dar_of(rs_res),
    }

    plc_res = _safe_call(lambda: plc.read_ports(meter, timeout=timeout, quiet=quiet))
    steps.append(plc_res)
    plc_dec = plc_res.get('decoded') if _is_ok(plc_res) else None
    profile['ports']['plc'] = {
        'oad': objects.OAD_PLC_PORTS,
        'supported': _is_ok(plc_res),
        'count': len(plc_dec) if isinstance(plc_dec, list) else (1 if plc_dec is not None else 0),
        'dar': _dar_of(plc_res),
    }

    for oad, key, reader in BLE_OBJECTS:
        res = _safe_call(lambda fn=reader: fn(meter, timeout=timeout, quiet=quiet))
        steps.append(res)
        ok = _is_ok(res)
        dec = res.get('decoded') if ok else None
        summary = None
        if ok:
            if key == 'modules' and isinstance(dec, list):
                desc = (dec[0].get('info') or {}).get('description') if dec and isinstance(dec[0], dict) else ''
                summary = f'共 {len(dec)} 个' + (f' ({desc})' if desc else '')
            else:
                summary = f'共 {len(dec)} 项' if isinstance(dec, list) else str(dec)
        profile['bluetooth'][oad] = {
            'key': key,
            'supported': ok,
            'dar': _dar_of(res),
            'error': _err_of(res),
            'summary': summary,
        }

    mod_res = _safe_call(lambda: modules.read_modules(meter, 0, timeout=timeout, quiet=quiet))
    steps.append(mod_res)
    if _is_ok(mod_res) and isinstance(mod_res.get('decoded'), list):
        logics = sorted({int(m['logic']) for m in mod_res['decoded'] if isinstance(m, dict) and 'logic' in m})
        profile['modules'] = {
            'supported': True,
            'dar': 0,
            'count': len(mod_res['decoded']),
            'logics': logics,
            'items': [{'logic': m.get('logic'), 'description': m.get('description')} for m in mod_res['decoded'] if isinstance(m, dict)],
        }
    else:
        profile['modules'] = {'supported': False, 'dar': _dar_of(mod_res), 'count': 0, 'logics': [], 'items': []}

    dir_res = _safe_call(lambda: modules.read_module_objects(meter, 0, timeout=max(timeout, 3.0), quiet=quiet))
    steps.append(dir_res)
    if _is_ok(dir_res) and isinstance(dir_res.get('decoded'), list):
        ois = sorted({f"{int(item['oi']):04X}" for item in dir_res['decoded'] if isinstance(item, dict) and isinstance(item.get('oi'), int)})
        profile['object_directory'] = {'supported': True, 'dar': 0, 'oi_count': len(ois), 'ois': ois}
    else:
        profile['object_directory'] = {'supported': False, 'dar': _dar_of(dir_res), 'oi_count': 0, 'ois': []}

    profile['elapsed'] = round(time.monotonic() - t0, 2)
    frz_ok = sum(1 for f in profile['freezes'].values() if f['supported'] and f['count'] > 0)
    ev_ok = sum(1 for e in profile['events'].values() if e['supported'])
    runlog.step('实表能力只读探明', f"冻结 {frz_ok}/{len(profile['freezes'])} · 事件 {ev_ok}/{len(profile['events'])} ({profile['elapsed']}s)", status='ok')
    return op.collection(profile, steps)
