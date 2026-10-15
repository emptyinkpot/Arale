# -*- coding: utf-8 -*-
"""电表接口：当前量、冻结、倍率与费率槽、厂内操作和参数恢复。"""
import time
from datetime import datetime, timedelta
from meterlib import transport, p698, p645
from meterlib.session import Session


class Meter(Session):
    """继承协议事务接口；设备数据和工程量操作集中在本类。"""

    def authenticate(self, dll=None, *, provider=None, authentication='symmetric',
                     mode='cipher_mac', verification='sid_mac', key_state=0,
                     chip='管理芯', connection=None, timeout=30, quiet=False, endpoint=None):
        """经698读取认证参数、建立并验证连接；后续读写自动使用安全传输。

        dll使用真实加密机SDK；provider可传入已有安全后端。新建SDK随会话关闭。
        """
        meter = self
        if authentication not in ('symmetric', 'signature'):
            raise ValueError('认证方式应为symmetric或signature')
        if (dll is None) == (provider is None):
            raise ValueError('认证需要指定一个SDK DLL或安全后端')
        with meter._lock:
            previous = (meter.security, meter._owned_security, meter.connection,
                        meter._send_limit, meter._remote_apdu_limit)
            owned = None
            try:
                if provider is None:
                    def read_value(oad, tag):
                        actual, value = meter.read(oad, chip, timeout, quiet)
                        if actual != tag:
                            raise p698.ProtocolError(f'{oad}认证参数类型错误: {actual}')
                        return value
                    esam_id = read_value('F1000200', 9)
                    counters = read_value('F1000700', 2)
                    if len(counters) != 3 or any(tag != 6 for tag, _ in counters):
                        raise p698.ProtocolError('ESAM计数器应为三个double-long-unsigned')
                    address = read_value('40010200', 9)
                    certificates = {}
                    if authentication == 'signature':
                        certificates = dict(server_certificate=read_value('F1000A00', 9),
                                            master_certificate=read_value('F1000C00', 9))
                    owned = provider = p698.Hsm(dll, esam_id, counter=counters[0][1],
                        broadcast_counter=counters[2][1],
                        meter_number=address, authentication=authentication, key_state=key_state,
                        timeout=timeout, endpoint=endpoint, **certificates)
                meter.security = p698.SecurityContext(provider, mode=mode, verification=verification)
                response = meter.connect(connection, chip, timeout, quiet)
                if not meter.security.authenticated:
                    raise p698.SecurityError('安全后端未完成连接认证')
            except BaseException as error:
                (meter.security, meter._owned_security, meter.connection,
                 meter._send_limit, meter._remote_apdu_limit) = previous
                if owned is not None:
                    try:
                        owned.close()
                    except Exception as cleanup_error:
                        error.add_note(f'认证后端清理失败: {cleanup_error}')
                raise
            meter._owned_security = owned
            if previous[1] is not None and previous[1] is not provider:
                previous[1].close()
            return response


    def value_metadata(self, oads, chip='管理芯', scales=None, timeout=3.0, quiet=False, available=None):
        """查询对象的实际单位倍率；本次已读到的倍率直接复用。"""
        fields = available or {}
        scales = {p698.oad_bytes(key).hex().upper(): value
                  for key, value in (scales or {}).items()}
        keys = list(dict.fromkeys(key for oad in oads for key in
                    p698.metadata_keys(scales.get(oad, p698.conversion_plan(oad)))))
        metadata = {key: fields[key] for key in keys if key in fields}
        missing = [key for key in keys if key not in metadata]
        if missing:
            try:
                metadata.update(self.read_batch(missing, chip, timeout, quiet))
            except (ValueError, TimeoutError) as exc:
                metadata.update((key, exc) for key in missing)
        return metadata


    def convert_values(self, fields, chip='管理芯', scales=None, timeout=3.0, quiet=False,
                       *, metadata=None):
        """自动查询倍率并逐项换算；单项失败保留为异常值。"""
        scales = {p698.oad_bytes(key).hex().upper(): value
                  for key, value in (scales or {}).items()}
        if metadata is None:
            metadata = self.value_metadata(fields, chip, scales, timeout, quiet, fields)
        result = {}
        for key, item in fields.items():
            try:
                result[key] = p698.convert_object(key, item, metadata, scales.get(key))
            except (ValueError, TimeoutError) as exc:
                result[key] = exc
        return result


    def rate_count(self, chip='管理芯', timeout=3.0, quiet=False):
        """通过698读取当前配置的费率数量。"""
        oad = p698.OAD_RATE_COUNT
        tag, count = self.read(oad, chip, timeout, quiet)
        if tag != 0x11 or not isinstance(count, int) or count < 1:
            raise p698.ProtocolError(f'{oad}费率数量返回异常：{(tag, count)}')
        return count


    def read_values(self, oads, chip='管理芯', *, slots=None, freeze=None, stamp=None,
                    pos=1, scales=None, timeout=3.0, quiet=False, compact=False):
        """读取多个当前值或冻结值，默认自动查询倍率并返回实际数值。"""
        keys = list(dict.fromkeys(p698.oad_bytes(key).hex().upper() for key in oads))
        if slots is not None and keys:
            if any(int(key[:4], 16) >= 0x1000 for key in keys):
                raise ValueError('slots参数用于电能量对象')
            if slots == 'all':
                indexes = range(1, self.rate_count(chip, timeout, quiet) + 2)
            else:
                indexes = tuple(slots)
                if not indexes or any(type(index) is not int or not 1 <= index <= 255 for index in indexes):
                    raise ValueError('slots应为all或OAD槽索引序列（1为总槽，2为费率1）')
            expanded = {key: [key[:6] + f'{index:02X}' for index in indexes] for key in keys}
            if scales:
                scales = {p698.oad_bytes(key).hex().upper(): value for key, value in scales.items()}
                scales = {slot: scales[key] for key, group in expanded.items()
                          if key in scales for slot in group} | scales
            keys = list(dict.fromkeys(slot for group in expanded.values() for slot in group))
        if freeze is None:
            fields = self.read_batch(keys, chip, timeout, quiet, compact=compact)
            return self.convert_values(fields, chip, scales, timeout, quiet)
        if slots is not None:
            values = {}
            for start in range(0, len(keys), 6):
                batch = keys[start:start + 6]
                try:
                    rows = self.read_record_values(freeze, batch, pos, stamp, chip,
                                                  scales, timeout, quiet, compact=compact)
                    if not rows:
                        raise p698.ReadError('未找到指定冻结记录')
                    values.update(rows[0]['values'])
                except (ValueError, TimeoutError) as exc:
                    values.update((key, exc) for key in batch)
            return values
        rows = self.read_record_values(freeze, keys, pos, stamp, chip,
                                      scales, timeout, quiet, compact=compact)
        if not rows:
            raise p698.ReadError('未找到指定冻结记录')
        return rows[0]['values']


    def read_energy_digits(self, ois, chip='管理芯', *, slots='all',
                           freeze=None, stamp=None, pos=1):
        """读取2/4位电量和原始尾数，保留空值及错误，按槽整理。"""
        from decimal import Decimal
        ois = tuple(dict.fromkeys(ois))
        indexes = (range(1, self.rate_count(chip) + 2) if slots == 'all'
                   else tuple(slots))
        result = []
        for oi in ois:
            keys = [oi + attr + f'{idx:02X}' for idx in indexes
                    for attr in ('02', '04', '06')]
            fields = {}
            for start in range(0, len(keys), 6):
                batch = keys[start:start + 6]
                try:
                    if freeze is None:
                        fields.update(self.read_batch(batch, chip))
                    else:
                        rows = self.read_record(freeze, batch, pos=pos,
                                                stamp=stamp, chip=chip)
                        if not rows:
                            raise p698.ReadError('未找到指定冻结记录')
                        fields.update(rows[0]['values'])
                except (ValueError, TimeoutError) as exc:
                    fields.update((key, exc) for key in batch)
            energy = self.convert_values({k: v for k, v in fields.items()
                                          if k[4:6] != '06'}, chip)
            for idx in indexes:
                suffix = f'{idx:02X}'
                tail = fields[oi + '06' + suffix]
                if isinstance(tail, Exception):
                    raw = tail
                elif tail[0] == 0:
                    raw = None
                elif isinstance(tail[1], int):
                    raw = tail[1]
                else:
                    raw = p698.ProtocolError(f'{oi}尾数返回非整数：{tail}')
                addition = (Decimal(raw) * Decimal('0.000001')
                            if isinstance(raw, int) else raw)
                four = energy[oi + '04' + suffix]
                composed = (four + addition if isinstance(four, Decimal)
                            and isinstance(addition, Decimal) else None)
                result.append(dict(oi=oi, slot=idx,
                    energy_2=energy[oi+'02'+suffix], energy_4=four,
                    tail_raw=raw, tail_kwh=addition,
                    energy_6_composed=composed))
        return result


    def read_value(self, oad, chip='管理芯', *, freeze=None, stamp=None,
                   pos=1, scale=None, timeout=3.0, quiet=False, compact=False):
        """读取一个当前值或冻结值；倍率读取或换算失败直接报错。"""
        key = p698.oad_bytes(oad).hex().upper()
        value = self.read_values((key,), chip, freeze=freeze, stamp=stamp,
                                 pos=pos, scales={key: scale} if scale is not None else None,
                                 timeout=timeout, quiet=quiet, compact=compact)[key]
        if isinstance(value, Exception):
            raise value
        return value


    def read_record_values(self, subclass, oads=(), pos=1, stamp=None,
                           chip='管理芯', scales=None, timeout=3.0, quiet=False,
                           *, compact=False):
        """读取冻结记录并自动换算，保留每条记录的序号和时标。"""
        rows = self.read_record(subclass, oads, pos, stamp, chip,
                                timeout, quiet, compact=compact)
        fields = {key: value for row in rows for key, value in row['values'].items()}
        # 所有记录共用本次查询的倍率，避免逐条重复通信。
        metadata = self.value_metadata(fields, chip, scales, timeout, quiet) if fields else {}
        for row in rows:
            row['values'] = self.convert_values(row['values'], chip, scales, timeout,
                                                quiet, metadata=metadata)
        return rows


    def read_record(self, subclass, oads=(), pos=1, stamp=None, chip='管理芯', timeout=3.0, quiet=False, *, compact=False):
        oad = f'50{subclass:02X}0200' if isinstance(subclass,int) else subclass
        columns = tuple(dict.fromkeys(('20230200','20210200',*oads)))
        rsd = (1,('20210200',(0x1C,stamp))) if stamp is not None else (9,pos)
        response = self.read_records(oad,rsd,[(0,key) for key in columns],chip,timeout,quiet,compact=compact)
        if response['columns'] != list(columns):
            raise p698.ProtocolError('记录应答列选与请求不一致')
        rows = []
        for values in response['rows']:
            seq,clock = values['20230200'],values['20210200']
            if seq[0] != 6 or clock[0] != 0x1C or not isinstance(clock[1],str):
                raise p698.ProtocolError('记录序号或时标类型错误')
            if stamp and clock[1] != stamp:
                raise p698.ProtocolError('指定时标读取返回了其它时标')
            rows.append({'seq':seq[1], 'stamp':clock[1], 'values':{key:values[key] for key in columns[2:]}})
        return rows


    def enter_factory(self, timeout=3.0):
        return self._factory(bytes.fromhex('0F55FF'),timeout)


    def exit_factory(self, timeout=3.0):
        return self._factory(bytes.fromhex('0FAA00'),timeout)


    def _factory(self, data, timeout):
        with self._lock:
            frame = p645.frame_645(0x1F,data,addr=b'\xAA' * 6)  # 厂内命令使用通配地址，99广播地址不返回应答。
            rx = transport.exchange_bytes(self.require_open(),frame,wait=timeout,peer='管理芯',what='厂内模式')
            # 保存混在645应答中的698上报，不清空接收缓冲。
            buffer = bytearray(rx)
            while (raw := p698.extract_frame(buffer)) is not None:
                decoded = self._accept_frame(raw, '管理芯', False)
                if decoded is not None:
                    self.pending.append(decoded)
            self.buffer.extend(buffer)  # 保留尚未收齐的698帧，下次事务继续接收。
            ctrl,body,why = p645.decode_645_reply(rx)
            if ctrl != 0x9F or body != b'':
                raise p698.ProtocolError(f'厂内模式应答异常: {ctrl}, {body}, {why}')
            return True


    def read_clock(self, chip='计量芯', timeout=3.0, quiet=False):
        tag,value = self.read(p698.OAD_CLOCK,chip,timeout,quiet)
        if tag != 0x1C or not isinstance(value,str):
            raise p698.ProtocolError(f'{chip}时钟数据类型错误')
        return value


    def set_clock(self, target, chip='计量芯', timeout=3.0, quiet=False):
        return self.write(p698.OAD_CLOCK,target,p698.D_DateTimeS,chip,timeout,quiet)


    def cross_time(self, target, before=25, after=5, chip='管理芯', *,
                   timeout=None, poll=1.0, quiet=False, energy_oads=(),
                   read_chips=None, slots=None):
        """拨至目标前before秒，阻塞至读回表钟达到目标后after秒。

        target接受datetime或YYYY-MM-DD HH:MM:SS字符串；timeout为总等待秒数。
        energy_oads指定采集电量，slots传给read_values；read_chips默认仅拨钟芯片。
        返回拨钟前、写入后、跨界后各芯片实读数据及电脑请求/应答时间。
        timeout限定拨钟和跨界等待；现场采集使用各读取方法的通信超时。
        本方法不恢复表钟，调用方可使用snapshot/restore统一恢复。
        """
        boundary = datetime.strptime(target, '%Y-%m-%d %H:%M:%S') if isinstance(target, str) else target
        if not isinstance(boundary, datetime) or boundary.tzinfo is not None:
            raise ValueError('target应为无时区的datetime或表钟字符串')
        if before < 0 or after < 0 or poll <= 0:
            raise ValueError('before、after应非负，poll应大于0')
        limit = before + after + 30 if timeout is None else timeout
        if limit <= 0:
            raise ValueError('timeout应大于0')
        boundary = boundary.replace(microsecond=0)
        start = (boundary - timedelta(seconds=before)).strftime('%Y-%m-%d %H:%M:%S')
        end = boundary + timedelta(seconds=after)
        chips = tuple(dict.fromkeys((chip,) if read_chips is None else read_chips))
        energy_oads = tuple(energy_oads)

        def capture(selected):
            readings = {}
            for selected_chip in selected:
                requested = datetime.now().isoformat(timespec='milliseconds')
                value = self.read_clock(selected_chip, quiet=quiet)
                answered = datetime.now().isoformat(timespec='milliseconds')
                item = dict(clock=value, requested_at=requested, answered_at=answered)
                if energy_oads:
                    requested = datetime.now().isoformat(timespec='milliseconds')
                    item['energy'] = self.read_values(energy_oads, chip=selected_chip,
                                                      slots=slots, quiet=quiet)
                    item['energy_requested_at'] = requested
                    item['energy_answered_at'] = datetime.now().isoformat(timespec='milliseconds')
                readings[selected_chip] = item
            return readings

        before_data = capture(chips)
        began = time.monotonic()
        deadline = began + limit
        dar = self.set_clock(start, chip, timeout=min(3.0, limit), quiet=quiet)
        if dar != 0:
            raise p698.ProtocolError(f'{chip}拨钟失败，DAR={dar}')
        # 先实读被写入芯片，再采集其余芯片，避免把写入目标当作实读值。
        written_data = capture(tuple(dict.fromkeys((chip, *chips))))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f'{chip}等待表钟达到{end}超时')
            clock = self.read_clock(chip, timeout=min(3.0, remaining), quiet=quiet)
            if datetime.strptime(clock, '%Y-%m-%d %H:%M:%S') >= end:
                return dict(boundary=boundary.strftime('%Y-%m-%d %H:%M:%S'),
                            start=start, clock=clock, elapsed=time.monotonic() - began,
                            set_response=dar, before=before_data,
                            written=written_data, after=capture(chips))
            time.sleep(min(poll, max(0, deadline - time.monotonic())))


    def freeze_config(self, subclass=2, chip='管理芯'):
        tag,data = self.read(f'50{subclass:02X}0300',chip)
        if tag != 1:
            raise p698.ProtocolError('冻结配置应为数组')
        entries = []
        for kind,row in data:
            if kind != 2 or len(row) != 3 or [x[0] for x in row] != [0x12,0x51,0x12]:
                raise p698.ProtocolError('冻结配置结构错误')
            entries.append((row[0][1],f'{row[1][1]:08X}',row[2][1]))
        return entries


    def configure_freeze(self, subclass, entries, chip='管理芯', channel=None):
        """按实际配置逐项删、加，保留其它通道；最后回读核对。"""
        current = self.freeze_config(subclass,chip)
        selected = lambda item: channel is None or int(item[1][4:6],16)>>5 == channel
        wanted = [item for item in entries if selected(item)]
        retained = [item for item in current if not selected(item)]
        if sorted(current) == sorted(retained+wanted):
            return current  # 配置相同就保留原记录区。
        for _,oad,_ in current:
            if not selected((0,oad,0)):
                continue
            dar = self.action(p698.compose_oad(0x5000 + subclass, 5),
                              int(oad,16), p698.D_OAD, chip)
            if dar:
                raise p698.ReadError(f'删除冻结对象{oad}: {p698.dar_reason(dar)}',dar)
        for period,oad,depth in wanted:
            params = [(p698.D_LongUnsigned,period), (p698.D_OAD,int(oad,16)),
                      (p698.D_LongUnsigned,depth)]
            dar = self.action(p698.compose_oad(0x5000 + subclass, 4),
                              params, p698.D_Struct, chip)
            if dar:
                raise p698.ReadError(f'添加冻结对象{oad}: {p698.dar_reason(dar)}',dar)
        actual = self.freeze_config(subclass,chip)
        if sorted(actual) != sorted(retained+wanted):
            raise p698.ProtocolError(f'冻结配置回读不符: {actual}')
        return actual


    def snapshot(self, chips=('计量芯','管理芯'), parameters=(), freezes=()):
        """参数为(chip,OAD)，冻结为(chip,子类)；读取失败即停止，避免无原值写入。"""
        state = {'started':time.monotonic(),'clocks':{},'parameters':{},'freezes':{}}
        for chip in chips:
            state['clocks'][chip] = self.read_clock(chip,quiet=True)
        for chip,oad in parameters:
            state['parameters'][chip,oad] = self.read(oad,chip)
        for chip,subclass in freezes:
            state['freezes'][chip,subclass] = self.freeze_config(subclass,chip)
        return state


    def restore(self, state, chips=None, tolerance=10):
        """逐项恢复并回读验证；一项失败继续恢复其它项，返回逐项结果。"""
        results = []
        for (chip,oad),original in state.get('parameters',{}).items():
            try:
                dar = self.write(oad,original,chip=chip)
                actual = self.read(oad,chip)
                results.append((f'{chip} {oad}',dar == 0 and actual == original,actual))
            except Exception as exc:
                results.append((f'{chip} {oad}',False,str(exc)))
        for (chip,subclass),original in state.get('freezes',{}).items():
            try:
                actual = self.configure_freeze(subclass,original,chip)
                results.append((f'{chip} 冻结{subclass}',True,actual))
            except Exception as exc:
                results.append((f'{chip} 冻结{subclass}',False,str(exc)))
        for chip,original in state.get('clocks',{}).items():
            if chips is not None and chip not in chips:
                continue
            try:
                elapsed = int(time.monotonic()-state['started'])
                target = (datetime.strptime(original,'%Y-%m-%d %H:%M:%S')+timedelta(seconds=elapsed)).strftime('%Y-%m-%d %H:%M:%S')
                dar = self.set_clock(target,chip)
                actual = self.read_clock(chip)
                gap = (datetime.strptime(actual,'%Y-%m-%d %H:%M:%S')-datetime.strptime(target,'%Y-%m-%d %H:%M:%S')).total_seconds()
                results.append((chip,dar == 0 and 0 <= gap <= tolerance,{'target':target,'actual':actual,'dar':dar}))
            except Exception as exc:
                results.append((chip,False,str(exc)))
        return results


    def write_value(self, oad, value, chip='管理芯', type_tag=None, scale=None, timeout=3.0, quiet=False, *, compact=False):
        """工程量按实际倍率反向编码后写入；原始写入使用write。"""
        key = p698.oad_bytes(oad).hex().upper()
        template = self.read(key,chip,timeout,quiet) if type_tag is None or type_tag in (1,2) else (type_tag,value)
        if type_tag is not None and template[0] != type_tag:
            raise p698.ProtocolError(f'{key}写入类型与设备返回类型不符')
        metadata = self.value_metadata([key], chip, {key: scale} if scale is not None else None, timeout, quiet)
        return self.write(key,p698.encode_object(key,value,template,metadata,scale),chip=chip,timeout=timeout,quiet=quiet,compact=compact)


    def read_energy(self, oi, digits=4, index=1, chip='管理芯', timeout=3.0, quiet=False, *, compact=False):
        attrs = {2:2,4:4,'tail':6,6:8}
        if digits not in attrs or not 0 <= index <= 255:
            raise ValueError('电量精度应为2、4、tail、6；索引应为0～255')
        number = int(oi,16) if isinstance(oi,str) else oi
        return self.read_value(f'{number:04X}{attrs[digits]:02X}{index:02X}', chip, timeout=timeout, quiet=quiet, compact=compact)


    def read_records_values(self, oad, rsd=(0,None), rcsd=(), chip='管理芯', timeout=3.0, quiet=False, *, compact=False):
        """读取通用记录，按CSD/ROAD列换算；保留应答结构、DAR及帧。"""
        result = self.read_records(oad,rsd,rcsd,chip,timeout,quiet,compact=compact)
        return self.convert_record_values(result, chip, timeout=timeout, quiet=quiet)


    def convert_record_values(self, response, chip='管理芯', *, scales=None, timeout=3.0, quiet=False):
        """换算已读取的CSD/ROAD记录，返回副本，保留原始事务。"""
        result = dict(response, rows=[dict(row) for row in response['rows']])
        csds = result['csds']
        keys = [key for kind,column in csds for key in
                ([f'{column:08X}'] if kind == 0 else [f'{child:08X}' for child in column[1]])]
        metadata = self.value_metadata(keys, chip, scales, timeout, quiet) if result['rows'] else {}
        for row in result['rows']:
            for kind,column in csds:
                key = f'{column if kind == 0 else column[0]:08X}'
                try:
                    item = row[key]
                    if isinstance(item, Exception):
                        raise item
                    if kind == 0:
                        row[key] = self.convert_values({key: item}, chip, scales, metadata=metadata)[key]
                    else:
                        if item == (0, None):
                            row[key] = None
                            continue
                        if item[0] != 2 or len(item[1]) != len(column[1]):
                            raise p698.ProtocolError('ROAD返回字段与关联对象不一致')
                        row[key] = {f'{child:08X}':self.convert_values({f'{child:08X}': value}, chip, scales, metadata=metadata)[f'{child:08X}']
                                    for child,value in zip(column[1],item[1])}
                except KeyError:
                    row[key] = p698.ProtocolError(f'记录缺少列{key}')
                except (ValueError,TimeoutError) as exc:
                    row[key] = exc
        return result
