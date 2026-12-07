# -*- coding: utf-8 -*-
"""698事务：收发、请求应答匹配、分帧、分页和安全会话。"""
from meterlib import frame as frame_types
import threading
import time
import uuid
from collections import Counter
from contextlib import nullcontext
from datetime import datetime
from common import profile, runlog
from meterlib import transport, p698


def chip_addr(chip=None):
    if isinstance(chip, (bytes, bytearray)):
        address = bytes(chip)
        p698.decode_address(address)
        return address
    afs = dict(profile.get('CHIP_AF') or {})
    if not afs:
        manage, meter = profile.get('MANAGE_AF'), profile.get('METER_AF')
        if manage is not None:
            afs['管理芯'] = manage
        if meter is not None:
            afs['计量芯'] = meter
    if chip is None:
        chip = profile.get('DEFAULT_CHIP') or (next(iter(afs)) if afs else None)
    if isinstance(chip, int):
        af = chip
    elif chip in afs:
        af = afs[chip]
    else:
        raise ValueError(f'未知芯片地址: {chip}')
    if af is None:
        raise ValueError(f'{chip}地址尚未配置')
    address = bytes([af]) + bytes(profile.Proxy().SERVER_TAIL)
    p698._address_end(address)
    return address



class Session:
    def __init__(self, port=None, baud=transport.DEFAULT_BAUD, raw=False, probe=True,
                 fragment_size=512, max_apdu=65536, security=None, *,
                 bytesize=transport.DEFAULT_BYTESIZE, parity=transport.DEFAULT_PARITY,
                 stopbits=transport.DEFAULT_STOPBITS, match=None, frame_gap=0.0,
                 response_gap=None):
        self.port, self.baud, self.raw, self.probe = port, baud, raw, probe
        self.bytesize, self.parity, self.stopbits = bytesize, parity, stopbits
        self.frame_gap = frame_gap  # 串口收发后至下一帧发送前的最小间隔，单位秒。
        self.response_gap = (profile.get('SERIAL_RESPONSE_GAP', 0.0)
                             if response_gap is None else response_gap)
        self._pending_response_gap = 0.0
        self.match = dict(match) if match is not None else None
        if fragment_size is not None and not 1 <= fragment_size <= 16000:
            raise ValueError("分帧长度应为1～16000或None")
        self.fragment_size, self.max_apdu = fragment_size, max_apdu
        self._segments = {}
        self.ser = None
        self.buffer = bytearray()
        self.pending = []  # 合法的主动上报及其它事务应答，供调用方取用。
        self._piid = 0
        self._lock = threading.RLock()
        self.security = security
        self.connection = None
        self._send_limit = self._remote_apdu_limit = None
        self._owned_security = None
        self._last_wire_end = 0.0
        self._transaction_trace = None


    @classmethod
    def attach(cls, ser):
        if ser is None:
            raise RuntimeError('串口尚未打开')
        session = getattr(ser, '_meter_session', None)
        if session is None or not isinstance(session, cls):
            previous = session
            session = cls()
            if previous is not None:
                session.__dict__.update(previous.__dict__)
            session.ser = ser
            ser._meter_session = session
        return session


    def open(self):
        if self.ser is None:
            self.ser = transport.open_com(self.port, self.baud, raw=self.raw, probe=self.probe,
                                          bytesize=self.bytesize, parity=self.parity,
                                          stopbits=self.stopbits, match=self.match)
            # 自动选口时已进行一次协议握手；接管其接收状态和PIID。
            previous = getattr(self.ser, '_meter_session', None)
            if previous:
                self.buffer, self.pending, self._piid = previous.buffer, previous.pending, previous._piid
                self._last_wire_end = previous._last_wire_end
            self.ser._meter_session = self
        return self


    def __enter__(self):
        return self.open()


    def __exit__(self, *exc):
        self.close()


    def close(self):
        ser, self.ser = self.ser, None
        owned, self._owned_security = self._owned_security, None
        security = self.security
        if owned is not None:
            self.security = None
        self.connection = None
        self._send_limit = self._remote_apdu_limit = None
        self._pending_response_gap = 0.0
        self.buffer.clear()
        self.pending.clear()
        self._segments.clear()
        errors = []
        for resource, method in ((ser, 'close'), (security, 'reset'), (owned, 'close')):
            if resource is not None:
                try:
                    getattr(resource, method)()
                except Exception as error:
                    errors.append(error)
        if errors:
            for error in errors[1:]:
                errors[0].add_note(str(error))
            raise errors[0]


    def require_open(self):
        if self.ser is None:
            raise RuntimeError('串口会话尚未打开')
        return self.ser


    def locked(self):
        """连续操作共用会话锁，例如收到旧速率应答后切换本地串口；允许嵌套exchange。"""
        return self._lock


    def reset_link_state(self):
        """新物理连接前丢弃旧连接的帧碎片、排队应答和协商状态。"""
        with self._lock:
            recorder = getattr(self.ser,'_record',None)
            if recorder is not None and (self.buffer or self.pending or self._segments):
                recorder('session_input_discarded', partial=bytes(self.buffer).hex().upper(),
                         pending=[v.get('raw') for v in self.pending], segments=self._segments)
            self.buffer.clear()
            self.pending.clear()
            self._segments.clear()
            self._pending_response_gap = 0.0
            self.connection = None
            self._send_limit = self._remote_apdu_limit = None


    def _log_context(self, chip):
        trace = self._transaction_trace
        return transport.log_context(self.ser, protocol='698', peer=str(chip), tag='698',
            transaction_id=trace['transaction_id'] if trace else None,
            **(trace.get('request_context', {}) if trace else {}))


    def _send_frame(self, frame, chip, quiet, deadline=None):
        ser = self.require_open()
        baud = getattr(ser, 'baudrate', None) or self.baud or transport.DEFAULT_BAUD
        serial_link = getattr(ser, 'transport_kind', None) != 'ble'
        gap = (0 if not serial_link else
               max(33 / baud, self.frame_gap) - (time.monotonic() - self._last_wire_end))
        if gap > 0:
            if deadline is not None and time.monotonic() + gap >= deadline:
                raise TimeoutError('等待帧间隔时事务预算耗尽')
            time.sleep(gap)
        wire = frame_types.Frame(b'\xFE' * 4 + bytes(frame), frame_types.PROTO_698)
        context = self._log_context(chip)
        if context['transaction_id'] is None:
            context['transaction_id'] = uuid.uuid4().hex
        fields = dict(n=len(wire), hex=wire.hex(' ').upper())
        runlog.emit('serial.tx.attempt', **context, **fields, channel='A')
        trace = self._transaction_trace
        attempt = dict(wire=bytes(wire), completed=False)
        if trace is not None:
            trace['stage'] = 'write'
            trace['tx_attempts'].append(attempt)
        sent_at = time.monotonic()
        try:
            transport.write_bytes(ser, wire, deadline=deadline)
        except Exception as exc:
            attempt.update(error=dict(type=type(exc).__name__, message=str(exc)),
                           written=getattr(exc, 'bytes_written', None))
            runlog.emit('serial.tx.error', **context, **fields, error=attempt['error'],
                        written=attempt['written'], channel='A')
            raise
        written_at = time.monotonic()
        self._last_wire_end = written_at
        if serial_link and self.frame_gap:
            # 显式配置的串口帧间隔从线路发送完计时；USB串口flush可能提前返回。
            bits = (1 + getattr(ser, 'bytesize', self.bytesize)
                    + (getattr(ser, 'parity', self.parity) != 'N')
                    + getattr(ser, 'stopbits', self.stopbits))
            self._last_wire_end = max(written_at, sent_at + len(wire) * bits / baud)
        attempt['completed'] = True
        attempt['written'] = len(wire)
        runlog.emit('serial.tx', **context, **fields, state='written',
                    display=None if quiet else {'kind': 'frame', 'direction': '发',
                    'frame': wire, 'protocol': frame_types.PROTO_698,
                    'peer': chip, 'what': '事务收发'}, channel='A')
        if trace is not None:
            trace['tx_frames'].append(bytes(wire))
            trace['stage'] = 'receive' 


    def _receive_frame(self, deadline, chip, quiet, errors):
        while time.monotonic() < deadline:
            if self._transaction_trace is not None:
                self._transaction_trace['validation_errors'] = errors
            raw = p698.extract_frame(self.buffer, errors)
            if raw is None:
                try:
                    chunk = transport.read_bytes(self.require_open())
                except Exception as exc:
                    runlog.emit('serial.rx.error', **self._log_context(chip),
                        partial_hex=bytes(self.buffer).hex().upper(),
                        error=dict(type=type(exc).__name__, message=str(exc)), channel='A')
                    raise
                self.buffer.extend(chunk)
                if chunk and self._transaction_trace is not None:
                    self._transaction_trace['rx_chunks'].append(dict(data=bytes(chunk), monotonic=time.monotonic()))
                if chunk:
                    self._last_wire_end = time.monotonic()
                if chunk and runlog.enabled():
                    runlog.emit('serial.rx', **self._log_context(chip), unit='chunk',
                                n=len(chunk), hex=chunk.hex(' ').upper(), channel='A')
                continue
            runlog.emit('serial.rx.frame', **self._log_context(chip), n=len(raw),
                        hex=raw.hex(' ').upper(), display=None if quiet else {
                        'kind': 'frame', 'direction': '收', 'frame': raw,
                        'protocol': frame_types.PROTO_698, 'peer': chip,
                        'what': '事务收发'}, channel='A')
            if self._transaction_trace is not None:
                self._transaction_trace['rx_frames'].append(bytes(raw))
            decoded = self._accept_frame(raw, chip, quiet)
            if decoded is not None:
                return decoded
        runlog.emit('serial.rx.timeout', **self._log_context(chip),
                    partial_hex=bytes(self.buffer).hex().upper(),
                    validation_errors=[dict(type=type(error).__name__, message=str(error)) for error in errors], channel='A')
        if errors:
            raise p698.ProtocolError(f'收到损坏帧，未取得匹配应答: {errors[-1]}')
        raise p698.CommunicationError(f'{chip}超时，未收到匹配应答')


    def _accept_frame(self, raw, chip, quiet):
        decoded = p698.decode_frame(raw)
        segment = decoded.get('segment')
        if segment is None or segment[0] == 2:
            return decoded
        key = (decoded['address'], decoded['ctrl'] & ~0x28)
        mode, number = segment
        if mode == 0:
            if number != 0:
                raise p698.ProtocolError('链路首帧序号应为0')
            self._segments[key] = {'next':1, 'parts':[decoded['apdu']], 'frames':[raw]}
        else:
            state = self._segments.get(key)
            if state is None or number != state['next']:
                raise p698.ProtocolError(f'链路分帧序号不连续: {number}')
            state['next'] = (number + 1) % 4096
            state['parts'].append(decoded['apdu'])
            state['frames'].append(raw)
        state = self._segments[key]
        if sum(map(len, state['parts'])) > self.max_apdu:
            del self._segments[key]
            raise p698.ProtocolError('重组APDU超过会话容量')
        ack_ctrl = (decoded['ctrl'] ^ 0x80) & ~0x08
        self._send_frame(p698.encode_segment(b'', decoded['address'], 2, number, ack_ctrl), chip, quiet)
        if mode == 1:
            del self._segments[key]
            decoded.update(apdu=b''.join(state['parts']), frames=state['frames'])
            decoded.pop('segment')
            return decoded
        return None


    def _send_request(self, request, address, deadline, chip, quiet, errors):
        size = self.fragment_size
        if self._send_limit is not None:
            # 完整帧开销9字节加地址；片段额外占2字节。
            available = self._send_limit - len(address) - 11
            if available < 1:
                raise p698.ProtocolError('协商的最大发送帧长度不足')
            size = available if size is None else min(size, available)
        if len(request) > self.max_apdu:
            raise p698.ProtocolError('请求APDU超过会话容量')
        if self._remote_apdu_limit is not None and len(request) > self._remote_apdu_limit:
            raise p698.ProtocolError('请求APDU超过服务器协商容量')
        if size is None or len(request) <= size:
            frame = p698.encode_frame(request, address, 0x81 if request[0] == 1 else 0x43)
            self._send_frame(frame, chip, quiet, deadline)
            return [frame]
        pieces = [request[start:start+size] for start in range(0, len(request), size)]
        frames = []
        for index, piece in enumerate(pieces):
            number = index % 4096
            mode = 0 if index == 0 else 1 if index == len(pieces)-1 else 3
            ctrl = 0x81 if request[0] == 1 else 0x43
            frame = p698.encode_segment(piece, address, mode, number, ctrl)
            frames.append(frame)
            self._send_frame(frame, chip, quiet, deadline)
            while True:
                received = self._receive_frame(deadline, chip, quiet, errors)
                if (p698.address_matches(address, received['address'])
                        and bool(received['ctrl'] & 0x80) != bool(ctrl & 0x80)
                        and received.get('segment') == (2, number)):
                    if received['apdu']:
                        raise p698.ProtocolError('分帧确认报文包含多余数据')
                    break
                self.pending.append(received)
        return frames


    def _response(self, address, service, kind, piid, deadline, chip, quiet, errors, description=None, security=None):
        remaining = len(self.pending)
        while True:
            if remaining:
                decoded = self.pending.pop(0)
                remaining -= 1
            else:
                decoded = self._receive_frame(deadline, chip, quiet, errors)
            direction = bool(decoded['ctrl'] & 0x80)
            if not p698.address_matches(address, decoded['address']) or direction != (service != 0x81) or 'segment' in decoded:
                self.pending.append(decoded)
                continue
            ud = decoded['apdu']
            if not ud:
                raise p698.ProtocolError('目标应答APDU为空')
            envelope = None
            if ud[0] == 0x90 and security is not None:
                envelope = p698.decode_response(ud)
                ud = security.unprotect(envelope)
                if not ud:
                    raise p698.ProtocolError('安全应答解包后APDU为空')
            response_code = ud[0]
            offset = 1 if response_code in (0x81, 0x82, 0x83, 0x84, 0xEE) else 2
            matches = response_code in (service, 0xEE)
            if response_code == service == 0x85 and kind in (1, 2, 3, 4):
                matches = len(ud) > 1 and ud[1] in (kind, 5)
            elif response_code == service and kind is not None:
                matches = len(ud) > 1 and ud[1] == kind
            if not matches or response_code != 0x90 and (len(ud) <= offset or ud[offset] & 63 != piid):
                self.pending.append(decoded)
                continue
            if security is not None and envelope is None:
                raise p698.SecurityError('安全事务收到未保护的应答')
            columns = None
            if description:
                if description['service_code'] == 0x45 and kind == 3:
                    columns = len(description['rcsd']) or None
                elif description['service_code'] == 0x49 and kind == 2:
                    columns = len(description['proxy']['rcsd']) or None
            if self._transaction_trace is not None:
                self._transaction_trace.update(stage='decode', response_apdu=bytes(ud))
            response = p698.decode_response(ud, columns=columns)
            if envelope is not None:
                response['security'] = envelope
            response['frame'] = decoded
            return response


    @staticmethod
    def _validate_result(request, response):
        if response['service_code'] in (0xEE, 0x90) or (response['service_code'] == 0x85 and response.get('kind') == 5):
            return
        service, kind = request['service_code'], request['kind']
        if service in (0x45, 0x46, 0x49):
            expected = request.get('proxy', request)
            if (service == 0x45 and kind in (1, 2)) or (service == 0x49 and kind == 1):
                keys = expected['oads'] if service == 0x45 else expected['items']
                if len(keys) != len(response['items']):
                    raise p698.ProtocolError('紧凑读响应结果数量与请求不一致')
                response.update(value_items=list(zip(keys, response['items'])), values=dict(zip(keys, response['items'])))
            elif (service == 0x45 and kind == 3) or (service == 0x49 and kind == 2):
                columns = [p698._column_key(csd) for csd in expected['rcsd']]
                response.update(oad=expected['oad'], csds=expected['rcsd'], columns=columns,
                                rows=[dict(zip(columns, row)) for row in response['rows']])
            else:
                items = expected['items']
                actual = response.get('dars', response.get('results', []))
                if len(items) != len(actual):
                    raise p698.ProtocolError('紧凑写入/动作响应数量与请求不一致')
                results = []
                for original, returned in zip(items, actual):
                    item = {'dar':returned} if isinstance(returned, int) else dict(returned)
                    item['omd' if service == 0x49 and kind in (5, 6) else 'oad'] = original['oad']
                    if service == 0x49 and kind in (4, 6):
                        item['read_oad'] = original['read_oad']
                    results.append(item)
                response['results'] = results
                if service == 0x46 and kind == 1:
                    response.update(results[0])
            return
        if service == 9:
            expected, actual = request['proxy'], response['proxy']
            if kind == 8:
                if [item['logic'] for item in expected['commands']] != [item['logic'] for item in actual['commands']]:
                    raise p698.ProtocolError('内部代理响应逻辑地址与请求不一致')
            elif kind == 7:
                if expected['oad'] != actual['oad']:
                    raise p698.ProtocolError('透明代理响应端口与请求不一致')
            elif kind == 2:
                if expected['tsa'] != actual['tsa']:
                    raise p698.ProtocolError('代理记录响应地址与请求不一致')
                Session._validate_result(dict(service_code=5, kind=3, records=[expected]), dict(service_code=0x85, kind=3, **actual['record']))
            else:
                if len(expected['servers']) != len(actual['servers']):
                    raise p698.ProtocolError('代理响应服务器数量与请求不一致')
                for target, returned in zip(expected['servers'], actual['servers']):
                    if target['tsa'] != returned['tsa']:
                        raise p698.ProtocolError('代理响应服务器地址与请求不一致')
                    if kind == 1:
                        Session._validate_result(dict(service_code=5, kind=2, oads=target['items']),
                            dict(service_code=0x85, kind=2, value_items=returned['items']))
                    else:
                        Session._validate_result(dict(service_code=6 if kind in (3, 4) else 7,
                            kind=3 if kind in (4, 6) else 2, items=target['items']),
                            dict(service_code=0x86 if kind in (3, 4) else 0x87,
                            kind=3 if kind in (4, 6) else 2, results=returned['items']))
            return
        if service == 5 and kind == 6:
            if request['oad'] != response['oad']:
                raise p698.ProtocolError('MD5响应OAD与请求不一致')
            return
        if service == 5 and kind in (1, 2):
            if Counter(key for key, _ in response['value_items']) != Counter(request['oads']):
                raise p698.ProtocolError('应答OAD与请求不一致')
        elif service == 5 and kind in (3, 4):
            results = [response] if kind == 3 else response['records']
            if len(results) != len(request['records']):
                raise p698.ProtocolError('记录应答数量与请求不一致')
            for expected, actual in zip(request['records'], results):
                # 空RCSD请求设备返回默认列；明确指定列时才逐项核对列选。
                if actual['oad'] != expected['oad'] or (expected['rcsd'] and actual['csds'] != expected['rcsd']):
                    raise p698.ProtocolError('记录应答对象或列选与请求不一致')
        elif service in (6, 7):
            results = [response] if kind == 1 else response['results']
            if len(results) != len(request['items']):
                raise p698.ProtocolError('写入/动作应答数量与请求不一致')
            for expected, actual in zip(request['items'], results):
                if actual.get('oad', actual.get('omd')) != expected['oad']:
                    raise p698.ProtocolError('写入/动作应答对象与请求不一致')
                if kind == 3 and actual['read_oad'] != expected['read_oad']:
                    raise p698.ProtocolError('写入/动作后读应答对象不一致')


    def _prepare_request(self, request, chip):
        request = bytearray(request)
        description = p698.decode_request(request)
        if description['service_code'] == 8:
            raise p698.ProtocolError('上报确认使用acknowledge_report发送')
        self._piid = self._piid % 63 + 1
        if description['piid'] is not None:
            offset = 1 if description['kind'] is None else 2
            mask = 0xC0 if description['service_code'] == 1 else 0x80
            request[offset] = request[offset] & mask | self._piid
        address = chip_addr(chip)
        description = p698.decode_request(request)
        security = self.security if description['service_code'] not in (1, 2, 0x10) else None
        return request, description, address, security


    def send(self, request, chip='管理芯', timeout=3.0, quiet=False):
        """发送APDU并返回实际发送帧；组播、广播无需等待应答。

        单地址分帧仍等待链路确认，不读取应用应答。组播、广播发送完整帧。
        """
        with self._lock, self.security._lock if self.security is not None else nullcontext():
            self.require_open()
            if timeout <= 0:
                raise ValueError('发送超时必须大于0')
            deadline = time.monotonic() + timeout
            request, description, address, security = self._prepare_request(request, chip)
            wire = security.protect(request, address=address) if security is not None else bytes(request)
            if p698.decode_address(address)['address_type'] in (2, 3):
                if len(wire) > self.max_apdu:
                    raise p698.ProtocolError('请求APDU超过会话容量')
                frame = p698.encode_frame(wire, address, 0x81 if description['service_code'] == 1 else 0x43)
                self._send_frame(frame, chip, quiet, deadline)
                return [frame]
            return self._send_request(wire, address, deadline, chip, quiet, [])


    def exchange(self, request, chip='管理芯', timeout=3.0, quiet=False):
        """序列化事务；成功返回及异常均携带相同的收发证据。"""
        with self._lock:
            if self._pending_response_gap:
                delay, self._pending_response_gap = self._pending_response_gap, 0.0
                time.sleep(delay)
            trace = dict(transaction_id=uuid.uuid4().hex, request_apdu=bytes(request), tx_frames=[], tx_attempts=[],
                rx_frames=[], rx_chunks=[], validation_errors=[], stage='prepare',
                started=time.monotonic(), timeout=timeout,
                initial_buffer=bytes(self.buffer))
            self._transaction_trace = trace
            runlog.emit('transaction.begin', **self._log_context(chip), timeout=timeout,
                        request_hex=bytes(request).hex().upper(), channel='A')
            try:
                response = self._exchange_transaction(request,chip,timeout,quiet)
                trace['stage'] = 'response'
                response['transaction'] = trace
                response_frames = response.get('frames') or response.get('frame', {}).get('frames', ())
                if (getattr(self.ser, 'transport_kind', None) != 'ble'
                        and len(response_frames) > 1):
                    self._pending_response_gap = self.response_gap
                return response
            except Exception as exc:
                trace['error'] = dict(type=type(exc).__name__,message=str(exc))
                exc.transaction = trace
                raise
            finally:
                trace['partial_buffer'] = bytes(self.buffer)
                trace['elapsed'] = time.monotonic()-trace['started']
                runlog.emit('transaction.error' if 'error' in trace else 'transaction.complete',
                    **self._log_context(chip), elapsed=trace['elapsed'], stage=trace['stage'],
                    error=trace.get('error'), partial_hex=trace['partial_buffer'].hex().upper(),
                    received_bytes=sum(len(chunk['data']) for chunk in trace['rx_chunks']), channel='A')
                self._transaction_trace = None

    def _exchange_transaction(self, request, chip='管理芯', timeout=3.0, quiet=False):
        with self._lock, self.security._lock if self.security is not None else nullcontext():
            self.require_open()
            if timeout <= 0:
                raise ValueError('事务超时必须大于0')
            deadline = time.monotonic() + timeout
            request, description, address, security = self._prepare_request(request, chip)
            if self._transaction_trace is not None:
                self._transaction_trace['request_apdu'] = bytes(request)
                objects = description.get('oads', []) or [item['oad'] for item in
                    description.get('items', description.get('records', [])) if 'oad' in item]
                if not objects and 'oad' in description:
                    objects = [description['oad']]
                self._transaction_trace['request_context'] = dict(
                    service=description['service_code'], service_kind=description['kind'],
                    objects=objects, address=address.hex().upper(), piid=self._piid)
                runlog.emit('transaction.request', **self._log_context(chip),
                            request_hex=bytes(request).hex().upper(), channel='A')
            piid = self._piid
            if p698.decode_address(address)['address_type'] in (2, 3):
                raise p698.ProtocolError('组播、广播无需应答，使用send发送')
            service, kind = description['service_code'] + 0x80, description['kind']
            errors = []
            while (old := p698.extract_frame(self.buffer)) is not None:
                decoded = self._accept_frame(old, chip, quiet)
                if decoded is not None:
                    self.pending.append(decoded)
            wire_request = security.protect(request, address=address) if security is not None else bytes(request)
            frames = self._send_request(wire_request, address, deadline, chip, quiet, errors)
            response = self._response(address, service, kind, piid, deadline, chip, quiet, errors, description, security)
            pages = []
            if response.get('kind') == 5 and service == 0x85 and kind != 5:
                merged = dict(service_code=0x85, piid=piid, kind=kind, values={}, value_items=[], records=[], follow_report=[])
                block = 1
                received_bytes = 0
                while True:
                    if response['block'] != block:
                        raise p698.ProtocolError(f'应用分块序号不连续: {response["block"]}/{block}')
                    pages.append(response)
                    received_bytes += len(response['apdu'])
                    if received_bytes > self.max_apdu:
                        raise p698.ProtocolError('应用分块应答超过会话容量')
                    if response['choice'] == 0:
                        raise p698.ReadError(p698.dar_reason(response['dar']), response['dar'])
                    if response['choice'] != (1 if kind in (1, 2) else 2):
                        raise p698.ProtocolError('续读结果类型与原请求不一致')
                    for key, value in response.get('value_items', []):
                        merged['value_items'].append((key, value))
                        merged['values'][key] = value
                    for record in response.get('records', []):
                        existing = next((item for item in merged['records'] if item['oad'] == record['oad']), None)
                        if existing is None:
                            merged['records'].append(dict(record, rows=list(record['rows'])))
                        else:
                            if existing['csds'] != record['csds'] or 'dar' in existing or 'dar' in record:
                                raise p698.ProtocolError('记录分块列选或结果不一致')
                            existing['rows'].extend(record['rows'])
                    merged['follow_report'].extend(response['follow_report'])
                    if response['last']:
                        break
                    if block == 65535:
                        raise p698.ProtocolError('应用分块序号溢出')
                    next_request = p698.encode_request('read_next', piid, block=block)
                    wire_next = security.protect(next_request, address=address) if security is not None else next_request
                    frames.extend(self._send_request(wire_next, address, deadline, chip, quiet, errors))
                    block += 1
                    response = self._response(address, service, 5, piid, deadline, chip, quiet, errors, description, security)
                    if response['service_code'] == 0xEE:
                        pages.append(dict(response))
                        break
                if response['service_code'] == 0xEE:
                    response['pages'] = pages[:]
                else:
                    merged['time_tag'] = response['time_tag']
                    if kind == 3:
                        if len(merged['records']) != 1:
                            raise p698.ProtocolError('单项记录请求返回多个记录对象')
                        merged.update(merged['records'][0])
                    response = dict(p698.decode_response(p698.encode_response(merged)), frame=response['frame'], pages=pages)
            self._validate_result(description, response)
            if pages and security is not None:
                response['security_pages'] = [page['security'] for page in pages]
            response['frames'] = [raw for page in (pages or [response])
                                 for raw in page['frame'].get('frames', [page['frame']['raw']])]
            response['request_frame'] = frames[0]
            response['request_frames'] = frames
            return response


    def acknowledge_report(self, report, chip='管理芯', quiet=False):
        with self._lock, self.security._lock if self.security is not None else nullcontext():
            if report['service_code'] != 0x88:
                raise p698.ProtocolError('上报确认需要ReportNotification')
            operation = {1:'report_ack', 2:'report_record_ack', 3:'report_transparent_ack'}[report['kind']]
            keys = list(report['values']) if report['kind'] == 1 else [item['oad'] for item in report['records']] if report['kind'] == 2 else []
            apdu = p698.encode_request(operation, report.get('piid_raw', report['piid']) & ~0x40, oads=keys)
            if 'security_factor' in report:
                if self.security is None:
                    raise p698.SecurityError('安全上报确认缺少安全后端')
                apdu = self.security.protect_ack(apdu, report)
            address = report.get('frame', {}).get('address', chip_addr(chip))
            frame = p698.encode_frame(apdu, address, 0x03)
            self._send_frame(frame, chip, quiet)
            return dict(request_apdu=apdu, tx_frames=[frame], address=address)


    def receive_report(self, chip='管理芯', timeout=3.0, quiet=False):
        """接收并验证一条主动上报，保留其它事务报文；确认由acknowledge_report发送。"""
        with self._lock, self.security._lock if self.security is not None else nullcontext():
            self.require_open()
            if timeout <= 0:
                raise ValueError('上报接收超时必须大于0')
            deadline, errors = time.monotonic() + timeout, []
            address = chip_addr(chip) if chip is not None else None
            def is_report(frame):
                return (frame['ctrl'] & 0x80 and 'segment' not in frame and frame['apdu']
                        and frame['apdu'][0] in (0x10, 0x88)
                        and (address is None or p698.address_matches(address, frame['address'])))
            while True:
                index = next((i for i, frame in enumerate(self.pending) if is_report(frame)), None)
                frame = self.pending.pop(index) if index is not None else self._receive_frame(deadline, chip, quiet, errors)
                if not is_report(frame):
                    self.pending.append(frame)
                    continue
                envelope = factor = None
                apdu = frame['apdu']
                if apdu[0] == 0x10:
                    if self.security is None:
                        raise p698.SecurityError('受保护上报缺少安全验证后端')
                    envelope = p698.decode_request(apdu)
                    apdu, factor = self.security.unprotect_report(envelope)
                report = p698.decode_response(apdu)
                if report['service_code'] != 0x88:
                    raise p698.ProtocolError('上报封装中的服务类型错误')
                report['frame'] = frame
                if envelope is not None:
                    report.update(security=envelope, security_factor=factor)
                return report


    def connect(self, connection=None, chip='管理芯', timeout=3.0, quiet=False):
        with self._lock, self.security._lock if self.security is not None else nullcontext():
            try:
                return self._connect(connection, chip, timeout, quiet)
            except Exception:
                if self.security is not None:
                    self.security.reset()
                self.connection = None
                self._send_limit = self._remote_apdu_limit = None
                raise


    def _connect(self, connection, chip, timeout, quiet):
        connection = dict(connection or {})
        authentication = connection.get('authentication', (0, None))[0]
        if self.security is not None and self.security.provider is not None:
            connection = self.security.connect_request(connection)
            authentication = connection.get('authentication', (0, None))[0]
        response = self._service_result(p698.encode_request('connect', 0, connection=connection), chip, timeout, quiet)
        if response['result']:
            raise p698.SecurityError(f'应用连接被拒绝: {response.get("error", response.get("result"))}')
        if authentication in (2, 3):
            if self.security is None:
                raise p698.SecurityError('加密认证需要服务器认证验证后端')
            self.security.connect_response(response)
        self.connection = response['connection']
        self._send_limit = min(connection.get('send_max',1024), self.connection['receive_max'])
        self._remote_apdu_limit = self.connection['apdu_max']
        return response


    def release(self, chip='管理芯', timeout=3.0, quiet=False):
        response = self._service_result(p698.encode_request('release', 0), chip, timeout, quiet)
        if response.get('result') != 0:
            raise p698.ProtocolError('应用连接释放失败')
        if self.security is not None:
            self.security.reset()
        self.connection = None
        self._send_limit = self._remote_apdu_limit = None
        return response


    def link(self, link_type=1, heartbeat=60, stamp=None, chip='管理芯', timeout=3.0, quiet=False):
        now = datetime.now() if stamp is None else datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S')
        clock = now.year.to_bytes(2, 'big') + bytes([now.month, now.day, now.isoweekday(), now.hour, now.minute, now.second]) + b'\x00\x00'
        return self.exchange(p698.encode_request('link', 0, link=dict(type=link_type, heartbeat=heartbeat, stamp=clock)), chip, timeout, quiet)


    def receive_link(self, chip='管理芯', timeout=3.0, quiet=False):
        """作为主站接收设备登录、心跳或退出登录请求。"""
        with self._lock:
            self.require_open()
            if timeout <= 0:
                raise ValueError('预连接接收超时必须大于0')
            deadline, errors = time.monotonic() + timeout, []
            address = chip_addr(chip) if chip is not None else None
            def matches(frame):
                return (frame['ctrl'] & 0x80 and 'segment' not in frame
                        and frame['apdu'][:1] == b'\x01'
                        and (address is None or p698.address_matches(address, frame['address'])))
            while True:
                index = next((i for i, frame in enumerate(self.pending) if matches(frame)), None)
                frame = self.pending.pop(index) if index is not None else self._receive_frame(deadline, chip, quiet, errors)
                if matches(frame):
                    result = p698.decode_request(frame['apdu'])
                    result['frame'] = frame
                    return result
                self.pending.append(frame)


    def acknowledge_link(self, request, result=0x80, chip='管理芯', quiet=False):
        """回应预连接，回显请求时间并记录主站收到、响应时间。"""
        with self._lock:
            if request['service_code'] != 1:
                raise p698.ProtocolError('预连接确认需要LINK-Request')
            def clock():
                now = datetime.now()
                return now.year.to_bytes(2, 'big') + bytes([now.month, now.day, now.isoweekday(),
                    now.hour, now.minute, now.second]) + (now.microsecond // 1000).to_bytes(2, 'big')
            response = dict(service_code=0x81, piid_raw=request['piid_raw'] & 0xBF, result=result,
                request_time=request['stamp'], receive_time=clock(), response_time=clock())
            address = request.get('frame', {}).get('address', chip_addr(chip))
            self._send_frame(p698.encode_frame(p698.encode_response(response), address, 0x01), chip, quiet)
            return response


    def _service_result(self, request, chip, timeout, quiet):
        response = self.exchange(request, chip, timeout, quiet)
        if response['service_code'] == p698.C_ErrorResponse:
            raise p698.ResponseError(response)
        return response


    def read_md5(self, oad, chip='管理芯', timeout=3.0, quiet=False):
        result = self._service_result(p698.encode_request('read_md5', 0, oad), chip, timeout, quiet)
        if 'dar' in result:
            raise p698.ReadError(p698.dar_reason(result['dar']), result['dar'])
        return result['md5']


    def proxy(self, operation, parameters, chip='管理芯', timeout=3.0, quiet=False, *, compact=False):
        if compact and operation == 'record' and not parameters.get('rcsd'):
            parameters = dict(parameters)
            original = self.proxy('record', parameters, chip, timeout, quiet)
            if 'dar' in original['record']:
                raise p698.ReadError(p698.dar_reason(original['record']['dar']), original['record']['dar'])
            parameters['rcsd'] = original['record']['csds']
        operation = 'proxy_' + operation
        if compact:
            operation = 'compact_' + operation
        result = self._service_result(p698.encode_request(operation, 0, proxy=parameters), chip, timeout, quiet)
        return result if compact else result['proxy']


    def read(self, oad, chip='管理芯', timeout=3.0, quiet=False, *, compact=False):
        key = p698.oad_bytes(oad).hex().upper()
        response = self._service_result(p698.encode_request('compact_read' if compact else 'read',0,key),chip,timeout,quiet)
        value = response['values'][key]
        if isinstance(value,p698.ReadError):
            raise value
        return value


    def read_batch(self, oads, chip='管理芯', timeout=3.0, quiet=False, *, compact=False):
        keys = list(dict.fromkeys(p698.oad_bytes(oad).hex().upper() for oad in oads))
        values = {}
        for start in range(0,len(keys),16):
            response = self._service_result(p698.encode_request('compact_read_batch' if compact else 'read_batch',0,oads=keys[start:start+16]),chip,timeout,quiet)
            values.update(response['values'])
        return values


    def write(self, oad, value, type_tag=None, chip='管理芯', timeout=3.0, quiet=False, *, compact=False):
        item = (type_tag,value) if type_tag is not None else value
        return self._service_result(p698.encode_request('compact_write' if compact else 'write',0,oad,value=item),chip,timeout,quiet)['dar']


    def action(self, omd, params=None, type_tag=None, chip='管理芯', timeout=3.0, quiet=False, timetag=None):
        item = (type_tag,params) if type_tag is not None else params
        return self._service_result(p698.encode_request('action',0,omd,value=item,timetag=timetag),chip,timeout,quiet)['dar']


    def write_batch(self, items, chip='管理芯', timeout=3.0, quiet=False, *, compact=False):
        return self.exchange(p698.encode_request('compact_write_batch' if compact else 'write_batch',0,items=items),chip,timeout,quiet)


    def action_batch(self, items, chip='管理芯', timeout=3.0, quiet=False):
        return self.exchange(p698.encode_request('action_batch',0,items=items),chip,timeout,quiet)


    def write_then_read(self, items, chip='管理芯', timeout=3.0, quiet=False):
        return self.exchange(p698.encode_request('write_then_read',0,items=items),chip,timeout,quiet)


    def action_then_read(self, items, chip='管理芯', timeout=3.0, quiet=False):
        return self.exchange(p698.encode_request('action_then_read',0,items=items),chip,timeout,quiet)


    def read_records(self, oad, rsd=(0,None), rcsd=(), chip='管理芯', timeout=3.0, quiet=False, *, compact=False):
        if compact and not rcsd:
            rcsd = self.read_records(oad, rsd, (), chip, timeout, quiet)['csds']
        result = self._service_result(p698.encode_request('compact_read_record' if compact else 'read_record',0,oad,rsd=rsd,rcsd=rcsd),chip,timeout,quiet)
        if 'dar' in result:
            raise p698.ReadError(p698.dar_reason(result['dar']),result['dar'])
        return result


    def read_record_batch(self, items, chip='管理芯', timeout=3.0, quiet=False):
        result = self._service_result(p698.encode_request('read_record_batch',0,items=items),chip,timeout,quiet)
        if 'dar' in result:
            raise p698.ReadError(p698.dar_reason(result['dar']),result['dar'])
        return result['records']



def _probe_clock(ser):
    """选口时用协议读钟确认目标，保存同一接收缓冲。"""
    try:
        tag, stamp = Session.attach(ser).read('40000200', chip='管理芯', timeout=transport._HANDSHAKE_TIMEOUT, quiet=True)
        if tag != 0x1C or not isinstance(stamp, str):
            raise p698.ProtocolError('管理芯时钟数据类型错误')
        return True, f'应答表钟={stamp}'
    except (ValueError, TimeoutError, OSError, RuntimeError) as exc:
        return False, str(exc)


transport.set_probe(_probe_clock, 'meterlib/session.py')
