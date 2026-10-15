"""698库离线验收：固定报文、边界数据、模拟串口和application读取。"""
import contextlib
import json
import sys
import unittest
from unittest.mock import patch
import hashlib
import io
import subprocess
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
import machine
import project
from meterlib import p698 as p
from application.meter import Meter
from meterlib.session import chip_addr
from meterlib.session import Session
from application.freezes import configured_records, trigger_instant
from application.mixed import energy, program

STAMP = '2026-09-30 19:00:00'
DATE = bytes.fromhex('07EA091E031300000000')
OAD = '00100401'


def normal(oad=OAD, value=(0x15, 12345), piid=1, kind=1):
    return dict(service_code=0x85, kind=kind, piid=piid, values={oad: value})


def record(oad='50020200', seq=1, columns=None):
    columns = columns or ['20230200', '20210200', OAD]
    fields = {'20230200': (6, seq), '20210200': (0x1C, STAMP), OAD: (0x15, 12345)}
    return dict(oad=oad, columns=columns, csds=[(0, int(key, 16)) for key in columns],
                rows=[{key: fields[key] for key in columns}])


class Serial:
    def __init__(self, respond):
        self.respond = respond
        self.buffer, self.tx, self.rx = bytearray(), [], bytearray()
        self.parts = []

    @property
    def in_waiting(self):
        return len(self.rx)

    def feed(self, frames):
        for frame in frames:
            self.rx.extend(frame)

    def write(self, data):
        # 强制短写，检验链路层能把请求写完。
        count = min(7, len(data))
        self.buffer.extend(data[:count])
        raw = p.extract_frame(self.buffer)
        if raw:
            frame = p.decode_frame(raw)
            self.tx.append(frame)
            self.feed(self.respond(self, frame) or [])
        return count

    def read(self, size):
        count = min(size, 5)
        chunk = bytes(self.rx[:count])
        del self.rx[:count]
        return chunk

    def flush(self):
        pass

    def close(self):
        pass


def session(respond, **options):
    meter = Meter(**options)
    meter.ser = Serial(respond)
    return meter


def response_frame(result, address=None):
    return p.encode_frame(p.encode_response(result), address or chip_addr(), 0xC3)


class Frames(unittest.TestCase):
    def test_serial_preamble_and_interframe_gap(self):
        meter = session(lambda *_:[])
        meter.ser.baudrate = 9600
        meter._last_wire_end = 1.0
        frame = p.encode_frame(b'abc', chip_addr())
        with patch('meterlib.session.time.monotonic',side_effect=[1.001,1.005]), \
             patch('meterlib.session.time.sleep') as sleep, \
             patch('meterlib.session.transport.write_bytes') as write:
            meter._send_frame(frame,'管理芯',True)
        sleep.assert_called_once()
        self.assertAlmostEqual(sleep.call_args.args[0],33/9600-0.001)
        write.assert_called_once_with(meter.ser,b'\xFE'*4+frame,deadline=None)
        self.assertEqual(meter._last_wire_end,1.005)

    def test_control_reserved_bits_and_link_piid(self):
        for ctrl in (0x53, 0x42, 0x47):
            with self.subTest(ctrl=ctrl), self.assertRaises(p.ProtocolError):
                p.encode_frame(b'abc', chip_addr(), ctrl)
            # 重算CRC，使错误仅来自控制域。
            raw = bytearray(p.encode_frame(b'abc', chip_addr()))
            raw[3] = ctrl
            end = 4 + len(chip_addr())
            raw[end:end+2] = p.crc_x25(raw[1:end]).to_bytes(2, 'little')
            raw[-3:-1] = p.crc_x25(raw[1:-3]).to_bytes(2, 'little')
            with self.assertRaises(p.ProtocolError):p.decode_frame(raw)
        apdu = bytearray(p.encode_response(dict(service_code=0x81, piid=1, result=0x80,
            request_time=DATE, receive_time=DATE, response_time=DATE)))
        apdu[1] |= 0x40
        with self.assertRaises(p.ProtocolError):p.decode_response(apdu)
        with self.assertRaises(p.ProtocolError):
            p.encode_response(dict(service_code=0x81, piid=0x41, result=0x80,
                request_time=DATE, receive_time=DATE, response_time=DATE))

    def test_known_wire_and_crc(self):
        self.assertEqual(p.crc_x25(b'123456789'), 0x906E)
        raw = bytes.fromhex('6817004305111111111111A16892050103200A0000008EDB16')
        decoded = p.decode_frame(raw)
        self.assertEqual(decoded['address'].hex(), '05111111111111a1')
        self.assertEqual(decoded['apdu'].hex(), '050103200a000000')
        self.assertEqual(p.encode_frame(decoded['apdu'], decoded['address']), raw)

    def test_crc_length_noise_partial(self):
        valid = p.encode_frame(b'abc', chip_addr())
        for position in (1, 4, len(valid)-4, len(valid)-2):
            bad = bytearray(valid)
            bad[position] ^= 1
            with self.subTest(position=position), self.assertRaises(p.ProtocolError):
                p.decode_frame(bad)
        damaged = bytearray(valid)
        damaged[-2] ^= 1
        buffer = bytearray(b'\x00garbage\x68\xff\x3f' + damaged + valid[:6])
        errors = []
        self.assertIsNone(p.extract_frame(buffer, errors))
        buffer.extend(valid[6:])
        self.assertEqual(p.extract_frame(buffer, errors), valid)
        self.assertTrue(errors)
        self.assertEqual(buffer, b'')

    def test_scramble_and_segments(self):
        for mode in range(4):
            raw = p.encode_segment(b'\x00\xff\x68', chip_addr(), mode, 19, 0xCB)
            decoded = p.decode_frame(raw)
            self.assertEqual(decoded['segment'], (mode, 19))
            self.assertEqual(decoded['apdu'], b'\x00\xff\x68')


class Data(unittest.TestCase):
    def test_quality_value_fixed_wire_and_conversion(self):
        raw = bytes.fromhex('611500000000000030390800')
        item = (97, ((21, 12345), 0))
        self.assertEqual(p.decode_data(raw), (item, len(raw)))
        self.assertEqual(p.encode_data(*item), raw)
        self.assertEqual(p.convert_object('00101E01', item, {'00100300':(89,(-2,30))}),
                         {'value':Decimal('123.45'), 'quality':0})
        with self.assertRaises(p.ProtocolError):p.decode_data(raw[:-2]+b'\x07\x00')

    def test_fixed_vectors(self):
        vectors = [
            ('00', (0, None)), ('0301', (3, True)), ('0580000000', (5, -2147483648)),
            ('06ffffffff', (6, 4294967295)), ('0f80', (15, -128)), ('108000', (16, -32768)),
            ('11ff', (17, 255)), ('12ffff', (18, 65535)),
            ('148000000000000000', (20, -(1 << 63))),
            ('15ffffffffffffffff', (21, (1 << 64)-1)), ('1602', (22, 2)),
            ('0408a5', (4, (8, b'\xa5'))), ('090200ff', (9, b'\x00\xff')),
            ('0a03414243', (10, 'ABC')), ('0c03e8a1a8', (12, '表')),
            ('173fc00000', (23, 1.5)), ('183ff8000000000000', (24, 1.5)),
            ('1c07ea091e130000', (28, STAMP)), ('1cffffffffffffff', (28, (255,)*7)),
            ('500010', (80, 16)), ('5100100401', (81, 0x00100401)),
            ('5380000300', (83, 0x80000300)), ('5401000f', (84, (1, 15))),
            ('55020511', (85, b'\x05\x11')), ('5602aabb', (86, b'\xaa\xbb')),
            ('57020102', (87, b'\x01\x02')), ('59fc21', (89, (-4, 33))),
        ]
        for wire, value in vectors:
            with self.subTest(wire=wire):
                raw = bytes.fromhex(wire)
                self.assertEqual(p.decode_data(raw), (value, len(raw)))
                self.assertEqual(p.encode_data(*value), raw)
        for tag, value in ((25, DATE), (26, DATE[:5]), (27, DATE[5:8])):
            raw = p.encode_data(tag, value)
            decoded, end = p.decode_data(raw)
            self.assertEqual(decoded, (tag, tuple(value)))
            self.assertEqual(end, len(raw))
            self.assertEqual(p.encode_data(*decoded), raw)

    def test_long_array_and_rejections(self):
        value = (1, [(21, 0xFFFFFFFFFFFFFFFF)] * 130)
        raw = p.encode_data(*value)
        self.assertEqual(raw[:3], b'\x01\x81\x82')
        self.assertEqual(p.decode_data(raw), (value, len(raw)))
        for raw in (b'\x15\x00', b'\x01\x02\x00', b'\x09\x81\x01\x00', b'\x03\x02', b'\x7f'):
            with self.subTest(raw=raw), self.assertRaises(p.ProtocolError):
                p.decode_data(raw)
        for value in (-1, 1 << 64, Decimal('0.1')):
            with self.subTest(value=value), self.assertRaises(p.ProtocolError):
                p.encode_data(21, value)

    def test_complex_types(self):
        road = (int('50020200', 16), [int(OAD, 16)])
        region = (0, (6, 1), (6, 10))
        samples = [(82, road), (88, region), (91, (0, int(OAD, 16))), (91, (1, road)),
                   (93, (42, b'ab')), (94, ((42, b'ab'), b'mac')),
                   (95, (6, 2, 8, 1, 0)), (96, [(0, int(OAD, 16)), (1, road)])]
        for choice in range(8):
            members = [] if choice < 2 else [4] if choice in (2, 4) else [b'ab'] if choice == 3 else [region]
            samples.append((92, (choice, members)))
        for choice in range(11):
            args = {0: None, 1: (int(OAD,16), (6,1)),
                    2: (int(OAD,16), (6,1), (6,10), (6,1)),
                    3: [(int(OAD,16), (6,1), (6,10), (6,1))],
                    4: (STAMP, (1,[])), 5: (STAMP,(1,[])),
                    6: (STAMP,STAMP,(1,15),(1,[])), 7: (STAMP,STAMP,(1,15),(1,[])),
                    8: (STAMP,STAMP,(1,15),(1,[])), 9: 3, 10: (3,(1,[]))}[choice]
            samples.append((90,(choice,args)))
        for value in samples:
            with self.subTest(value=value):
                raw = p.encode_data(*value)
                self.assertEqual(p.decode_data(raw), (value,len(raw)))


class APDU(unittest.TestCase):
    def test_historical_serial_captures(self):
        captures = sorted((ROOT / 'project/tests_com/log').glob('*.jsonl'))
        if not captures:
            self.skipTest('没有历史串口报文')
        counts = {'serial.tx': 0, 'serial.rx': 0}
        for path in captures:
            buffers = {kind: bytearray() for kind in counts}
            for line in path.read_text(encoding='utf-8').splitlines():
                item = json.loads(line)
                kind = item.get('kind')
                if kind not in buffers or not item.get('hex'):
                    continue
                buffers[kind].extend(bytes.fromhex(item['hex']))
                while (raw := p.extract_frame(buffers[kind])) is not None:
                    frame = p.decode_frame(raw)
                    if 'segment' in frame:
                        continue
                    with self.subTest(file=path.name, sequence=item.get('seq')):
                        if kind == 'serial.tx':
                            p.decode_request(frame['apdu'])
                        else:
                            response = p.decode_response(frame['apdu'])
                            self.assertEqual(p.encode_response(response), frame['apdu'])
                        counts[kind] += 1
        self.assertGreater(counts['serial.tx'], 0)
        self.assertGreater(counts['serial.rx'], 0)
        print('历史串口回放：', len(captures), '份日志，', counts)

    def test_duplicate_oad_values_are_preserved(self):
        raw = bytes.fromhex('85020302001004010115000000000000000100100401011500000000000000020000')
        decoded = p.decode_response(raw)
        self.assertEqual(decoded['value_items'], [(OAD, (21, 1)), (OAD, (21, 2))])
        self.assertEqual(decoded['values'][OAD], (21, 2))
        self.assertEqual(p.encode_response(decoded), raw)
        request = p.encode_request('read_batch', 3, oads=[OAD, OAD])
        self.assertEqual(p.decode_request(request)['oads'], [OAD, OAD])

    def test_requests(self):
        cases = [('read', dict(oad=OAD)), ('read_batch',dict(oads=[OAD,'20000200'])),
                 ('write',dict(oad=OAD,value=(21,4))), ('action',dict(oad='50000300',value=(18,0))),
                 ('read_record',dict(oad='50020200',rcsd=[(0,int(OAD,16))],rsd=(9,1))),
                 ('read_record_batch',dict(items=[('50020200',(0,None),[(0,int(OAD,16))])])),
                 ('read_next',dict(block=1)), ('release',dict()), ('connect',dict()),
                 ('link',dict(link=dict(type=1,heartbeat=60,stamp=DATE))),
                 ('report_ack',dict(oads=[OAD])), ('report_record_ack',dict(oads=['50020200']))]
        for name in ('write_batch','action_batch','write_then_read','action_then_read'):
            item = (OAD,(21,4),OAD,1) if 'then' in name else (OAD,(21,4))
            cases.append((name,dict(items=[item])))
        for auth in ((0,None),(1,'123456'),(2,(b'a',b'b')),(3,(b'a',b'b'))):
            cases.append(('connect',dict(connection=dict(authentication=auth))))
        for choice in (0,1):
            for verification in ((0,((42,b'sid'),b'mac')),(1,b'rn'),(2,(b'rn',b'mac')),(3,(42,b'sid'))):
                cases.append(('security',dict(security=dict(choice=choice,payload=b'payload',verification=verification))))
        for name, kwargs in cases:
            with self.subTest(operation=name,kwargs=kwargs):
                decoded = p.decode_request(p.encode_request(name,3,**kwargs))
                self.assertEqual(decoded['service_code'], {'security':16,'link':1,'connect':2,'release':3}.get(name,decoded['service_code']))
                if name != 'security':
                    self.assertEqual(decoded['operation'],name)
        self.assertEqual(p.encode_request('read',3,'200A0000').hex(),'050103200a000000')
        self.assertEqual(p.encode_request('write',3,OAD,value=(21,4)).hex(),'0601030010040115000000000000000400')

    def test_responses_and_follow(self):
        rec = record()
        cases = [normal(),normal(kind=2), normal(value=p.ReadError('拒绝',3)),
                 dict(service_code=0x85,kind=3,piid=1,**rec),
                 dict(service_code=0x85,kind=4,piid=1,records=[rec]),
                 dict(service_code=0x85,kind=5,piid=1,last=True,block=1,choice=1,values={OAD:(21,1)}),
                 dict(service_code=0x85,kind=5,piid=1,last=True,block=1,choice=2,records=[rec]),
                 dict(service_code=0x85,kind=5,piid=1,last=True,block=1,choice=0,dar=3),
                 dict(service_code=0x82,piid=1,factory=b'x'*32,connection={},result=0,authentication=(b'rn',b'sig')),
                 dict(service_code=0x83,piid=1,result=0),
                 dict(service_code=0x84,piid=1,connect_time=STAMP,release_time=STAMP),
                 dict(service_code=0x81,piid=1,result=0,request_time=DATE,receive_time=DATE,response_time=DATE),
                 dict(service_code=0xEE,piid=1,error=2),
                 dict(service_code=0x88,kind=1,piid=1,values={OAD:(21,1)}),
                 dict(service_code=0x88,kind=2,piid=1,records=[rec]),
                 dict(service_code=0x90,choice=0,payload=b'a',verification=b'mac'),
                 dict(service_code=0x90,choice=1,payload=b'cipher'),
                 dict(service_code=0x90,choice=2,dar=3)]
        for service in (0x86,0x87):
            for kind in (1,2,3):
                entry = dict(dar=0,read_oad=OAD,value=(21,5),data=(6,2))
                entry['oad' if service==0x86 else 'omd'] = OAD
                cases.append(dict(service_code=service,piid=1,kind=kind,**(entry if kind==1 else dict(results=[entry]))))
        for value in cases:
            with self.subTest(service=value['service_code'],kind=value.get('kind')):
                raw = p.encode_response(value)
                self.assertEqual(p.encode_response(p.decode_response(raw)),raw)
                with self.assertRaises(p.ProtocolError):
                    p.decode_response(raw+b'\x00')
        for follow in ([dict(oad=OAD,value=(21,7))],[rec]):
            value = dict(normal(),follow_report=follow,time_tag=(STAMP,(0,30)))
            raw=p.encode_response(value)
            self.assertEqual(p.encode_response(p.decode_response(raw)),raw)
        self.assertEqual(p.encode_response(dict(service_code=0x90,choice=0,payload=b'a',verification=b'mac')).hex(),
                         '900001610100036d6163')
        self.assertEqual(p.encode_response(dict(service_code=0x88,kind=1,piid=1,values={OAD:(21,1)})).hex(),
                         '8801010100100401011500000000000000010000')

    def test_twelve_columns_offsets(self):
        columns = ['00100401','00200401','00300401','00400401','00500401','00600401',
                   '00700401','00800401','01100401','01200401','02100401','02200401']
        # 手工拼报文，用不同值检查最后一列没有吞入后面的字节。
        raw = bytes.fromhex('850301500202000c') + b''.join(b'\x00'+bytes.fromhex(key) for key in columns)
        raw += b'\x01\x01' + b''.join(b'\x15'+(i+1).to_bytes(8,'big') for i in range(12)) + b'\x00\x00'
        result = p.decode_response(raw)
        self.assertEqual([result['rows'][0][key] for key in columns], [(21,i+1) for i in range(12)])


class Transactions(unittest.TestCase):
    def test_transaction_timeout_includes_write_and_all_read_pages(self):
        from meterlib import session as session_module
        for paged in (False, True):
            with self.subTest(paged=paged):
                ticks, budgets = [100.0], []
                def respond(serial, frame):
                    request = p.decode_request(frame['apdu'])
                    if not paged:
                        return [response_frame(normal(OAD, (21, 1), request['piid']))]
                    block = 1 if request['operation'] != 'read_next' else 2
                    return [response_frame(dict(service_code=0x85, kind=5, piid=request['piid'],
                        last=block == 2, block=block, choice=1, values={OAD:(21, block)}))]
                meter = session(respond)
                def timed_write(data, timeout):
                    budgets.append(timeout)
                    ticks[0] += .06 if paged else .08
                    offset = 0
                    while offset < len(data):
                        offset += meter.ser.write(data[offset:])
                    return len(data)
                meter.ser.write_with_timeout = timed_write
                original_read = meter.ser.read
                def read(size):
                    ticks[0] += .001 if paged else .005
                    return original_read(size)
                meter.ser.read = read
                with patch.object(session_module.time, 'monotonic', lambda: ticks[0]), \
                     patch.object(session_module.time, 'sleep', lambda n: ticks.__setitem__(0, ticks[0] + n)):
                    with self.assertRaises((p.CommunicationError, TimeoutError)):
                        meter.exchange(p.encode_request('read', 0, OAD), timeout=.1, quiet=True)
                self.assertAlmostEqual(budgets[0], .1)
                self.assertLess(ticks[0], 100.17)
                if paged:
                    self.assertEqual(len(budgets), 2)
                    self.assertLess(budgets[1], .04)

    def test_factory_commands_use_historical_wildcard_address(self):
        meter = session(lambda *_: [])
        reply = bytes.fromhex('FE FE FE FE 68 11 11 11 11 11 11 68 9F 00 D5 16')
        with patch('application.meter.transport.exchange_bytes', return_value=reply) as exchange:
            self.assertTrue(meter.enter_factory())
            self.assertEqual(exchange.call_args.args[1], bytes.fromhex(
                'FE FE FE FE 68 AA AA AA AA AA AA 68 1F 03 42 88 32 EA 16'))
            self.assertTrue(meter.exit_factory())
            self.assertEqual(exchange.call_args.args[1], bytes.fromhex(
                'FE FE FE FE 68 AA AA AA AA AA AA 68 1F 03 42 DD 33 40 16'))

    def test_group_and_broadcast_send_without_reply(self):
        for address in (p.encode_address('123456', address_type=2),
                        p.encode_address('', address_type=3)):
            meter = session(lambda *_:[], fragment_size=1)
            meter.ser.read = lambda _:self.fail('组播、广播不应等待应答')
            request = p.encode_request('write', 0, '40000200', value=(28, STAMP))
            sent = meter.send(request, address, quiet=True)
            self.assertEqual(len(sent), 1)
            frame = p.decode_frame(sent[0])
            self.assertNotIn('segment', frame)
            self.assertEqual(frame['address'], address)
            self.assertEqual(p.decode_request(frame['apdu'])['items'][0]['value'], (28, STAMP))
            with self.assertRaises(p.ProtocolError):meter.exchange(request, address, quiet=True)

    def test_repeated_read_request_and_batch_deduplication(self):
        def respond(ser, frame):
            request = p.decode_request(frame['apdu'])
            entries = [(key, (21, index + 1)) for index, key in enumerate(request['oads'])]
            return [response_frame(dict(service_code=0x85, kind=request['kind'], piid=request['piid'],
                                        value_items=entries, values=dict(entries)))]
        meter = session(respond)
        result = meter.exchange(p.encode_request('read_batch', 0, oads=[OAD, OAD]), quiet=True)
        self.assertEqual(result['value_items'], [(OAD, (21, 1)), (OAD, (21, 2))])
        self.assertEqual(meter.read_batch([OAD, OAD], quiet=True), {OAD: (21, 1)})
        self.assertEqual(p.decode_request(meter.ser.tx[-1]['apdu'])['oads'], [OAD])

    def test_default_record_columns(self):
        for paged in (False, True):
            def respond(ser, frame):
                req = p.decode_request(frame['apdu'])
                block = 1 if req['operation'] != 'read_next' else req['block'] + 1
                if block == 1:
                    self.assertEqual(req['rcsd'], [])
                item = record(seq=block)
                response = (dict(service_code=0x85, kind=5, piid=req['piid'],
                                 block=block, last=block==2, choice=2, records=[item])
                            if paged else dict(service_code=0x85, kind=3, piid=req['piid'], **item))
                return [response_frame(response)]
            meter = session(respond)
            result = meter.read_records('50020200', (0, None), [], quiet=True)
            self.assertEqual(result['csds'], record()['csds'])
            self.assertEqual([row['20230200'][1] for row in result['rows']],
                             [1, 2] if paged else [1])

    def test_large_catalog_response_keeps_wire_frames(self):
        from application.mixed import commands
        columns = ['20230200','20210200', *[f'{oi:04X}0401' for oi in (0x10,0x20,0x30,0x40,0x50,0x60,0x70,0x80,0x110,0x120,0x210,0x220)]]
        csds = [(0,int(key,16)) for key in columns]
        def respond(ser,frame):
            req = p.decode_request(frame['apdu'])
            block = 1 if req['operation'] != 'read_next' else req['block']+1
            rows = [dict(zip(columns, [(6,(block-1)*100+i),(28,STAMP), *[(21,n) for n in range(12)]])) for i in range(100)]
            rec = dict(oad='50020200',csds=csds,rows=rows)
            return [response_frame(dict(service_code=0x85,kind=5,piid=req['piid'],
                        block=block,last=block==2,choice=2,records=[rec]))]
        meter = session(respond)
        meter.ser._meter_session = meter
        request = p.encode_frame(p.encode_request('read_record',0,'50020200',rcsd=csds),chip_addr())
        spec = dict(id='698.read.large',kind='read',check={'expect':'get_rec'})
        tx, wire, result = commands._catalog_exchange(meter.ser,request,3,spec,quiet=True)
        self.assertGreater(len(result['apdu']),16383)
        self.assertEqual(len(result['rows']),200)
        self.assertEqual(result['rows'][-1]['20230200'],(6,199))
        self.assertEqual(wire,b''.join(result['frames']))
        self.assertEqual(len(result['frames']),2)
        self.assertEqual(commands.machine_verdict(spec,wire,result)[0],'PASS')
        for frame in result['frames']:
            self.assertEqual(p.decode_response(p.decode_frame(frame)['apdu'])['kind'],5)

    def test_unrelated_crc_and_matching(self):
        def respond(ser,frame):
            request=p.decode_request(frame['apdu'])
            piid=request['piid']
            wrongaddr=bytearray(frame['address']); wrongaddr[1]^=1
            bad=bytearray(response_frame(normal(piid=piid)));bad[-2]^=1
            report=dict(service_code=0x88,kind=1,piid=9,values={OAD:(21,9)})
            return [bytes(bad),response_frame(normal(piid=piid),wrongaddr),
                    response_frame(normal(piid=piid+1)),response_frame(report),response_frame(normal(piid=piid))]
        meter=session(respond)
        self.assertEqual(meter.read(OAD,quiet=True),(21,12345))
        self.assertEqual(len(meter.pending),3)
        meter.acknowledge_report(p.decode_response(meter.pending[-1]['apdu']),quiet=True)
        self.assertEqual(p.decode_request(meter.ser.tx[-1]['apdu'])['operation'],'report_ack')

    def test_wrong_oad_and_refusal(self):
        meter=session(lambda ser,frame:[response_frame(normal('00200401'))])
        with self.assertRaises(p.ProtocolError):meter.read(OAD,quiet=True)
        meter=session(lambda ser,frame:[response_frame(normal(value=p.ReadError('拒绝',3)))])
        with self.assertRaises(p.ReadError) as error:meter.read(OAD,quiet=True)
        self.assertEqual(error.exception.dar,3)
        meter=session(lambda ser,frame:[response_frame(dict(service_code=0xEE,piid=1,error=2))])
        with self.assertRaises(p.ReadError):meter.read_record_batch([('50020200',(0,None),[])],quiet=True)

    def test_incoming_and_outgoing_fragments(self):
        reply=p.encode_response(normal())
        replies=[p.encode_segment(reply[:3],chip_addr(),0,0),
                 p.encode_segment(reply[3:8],chip_addr(),3,1),
                 p.encode_segment(reply[8:],chip_addr(),1,2)]
        def respond(ser,frame):
            mode,number=frame.get('segment',(-1,0))
            if mode==2:
                return [replies[number+1]] if number < 2 else []
            if mode in (0,3,1):
                ser.parts.append(frame['apdu'])
                if mode!=1:return [p.encode_segment(b'',frame['address'],2,number)]
                request=p.decode_request(b''.join(ser.parts))
                self.assertEqual(request['oad'],OAD)
                return [p.encode_segment(b'',frame['address'],2,number),replies[0]]
            return [replies[0]]
        meter=session(respond,fragment_size=3)
        self.assertEqual(meter.read(OAD,quiet=True),(21,12345))
        self.assertEqual([f['segment'] for f in meter.ser.tx],[(0,0),(3,1),(1,2),(2,0),(2,1),(2,2)])

    def test_page_read_and_record_merge(self):
        for records in (False,True):
            def respond(ser,frame):
                request=p.decode_request(frame['apdu'])
                block=1 if request['operation']!='read_next' else request['block']+1
                value=dict(service_code=0x85,kind=5,piid=request['piid'],last=block==2,block=block,choice=2 if records else 1)
                if records:value['records']=[record(seq=block)]
                else:value['values']={OAD if block==1 else '00200401':(21,block)}
                return [response_frame(value)]
            meter=session(respond)
            if records:
                result=meter.read_records('50020200',(0,None),record()['csds'],quiet=True)
                self.assertEqual([r['20230200'][1] for r in result['rows']],[1,2])
                self.assertEqual(len(result['pages']),2)
            else:
                self.assertEqual(meter.read_batch([OAD,'00200401'],quiet=True),{OAD:(21,1),'00200401':(21,2)})
            self.assertEqual(p.decode_request(meter.ser.tx[-1]['apdu'])['block'],1)

    def test_batch_write_action_thenread(self):
        def respond(ser,frame):
            req=p.decode_request(frame['apdu'])
            entries=[]
            for item in req['items']:
                entry=dict(dar=0,read_oad=item.get('read_oad',OAD),value=(21,3),data=(6,1))
                entry['oad' if req['service_code']==6 else 'omd']=item['oad']
                entries.append(entry)
            return [response_frame(dict(service_code=req['service_code']+128,kind=req['kind'],piid=req['piid'],results=entries))]
        meter=session(respond)
        self.assertEqual(meter.write_batch([(OAD,(21,4))],quiet=True)['results'][0]['dar'],0)
        self.assertEqual(meter.action_then_read([(OAD,(0,None),OAD,0)],quiet=True)['results'][0]['value'],(21,3))


class Application(unittest.TestCase):
    def test_energy_array_uses_protocol_decoder(self):
        values = [(20, -123), (21, 456)] * 65
        data = p.encode_data(1, values)
        apdu = p.encode_response(normal(value=(1, values)))
        self.assertEqual(energy.energy_ele_raw(apdu), data)
        result = energy.energy_col_parse(data)
        self.assertEqual(result['count'], 130)
        self.assertEqual(result['slots'], values)
        self.assertEqual(result['tail'], b'')
        with self.assertRaises(p.ProtocolError):
            energy.energy_ele_raw(apdu[:-1])
        with self.assertRaises(p.ReadError):
            energy.energy_ele_raw(p.encode_response(normal(value=p.ReadError('拒绝', 3))))

    def setUp(self):
        self.fields={OAD:(21,12345),'00100500':(89,(-4,33)),
                     '00100400':(1,[(21,12345),(21,98765)]),
                     '202C0200':(2,[(6,125),(6,3)]),'202C0301':(89,(-2,41)),'202C0302':(89,(0,255))}
        def respond(ser,frame):
            req=p.decode_request(frame['apdu'])
            if req['operation'] in ('write','action'):
                return [response_frame(dict(service_code=req['service_code']+128,kind=1,piid=req['piid'],oad=req['oad'],dar=0))]
            return [response_frame(dict(service_code=0x85,kind=req['kind'],piid=req['piid'],
                        values={key:self.fields.get(key,p.ReadError('未定义',4)) for key in req['oads']}))]
        self.meter=session(respond)

    def test_numerical_and_raw_reads(self):
        self.assertEqual(self.meter.read_value(OAD,quiet=True),Decimal('1.2345'))
        self.assertEqual(self.meter.read_energy('0010',quiet=True),Decimal('1.2345'))
        self.assertEqual(self.meter.read_value('00100400',quiet=True),[Decimal('1.2345'),Decimal('9.8765')])
        self.assertEqual(self.meter.read(OAD,quiet=True),(21,12345))
        self.assertEqual(self.meter.read_value('202C0200',quiet=True),[Decimal('1.25'),Decimal(3)])
        self.assertEqual(self.meter.read_value(OAD,scale=-2,quiet=True),Decimal('123.45'))
        result=self.meter.read_values([OAD,'00200401'],quiet=True)
        self.assertIsInstance(result['00200401'],p.ReadError)
        del self.fields['00100500']
        with self.assertRaises(p.ReadError):self.meter.read_value(OAD,quiet=True)

    def test_session_values_follow_device_multiplier(self):
        for scale in (-6, -4, -2, 0, 2):
            self.fields['00100500'] = (89, (scale, 33))
            self.assertEqual(self.meter.read_value(OAD, quiet=True),
                             Decimal(12345).scaleb(scale))
        self.fields['40000200'] = (28, STAMP)
        self.assertEqual(self.meter.read_value('40000200', quiet=True), STAMP)
        del self.fields['00100500']
        with self.assertRaises(p.ReadError):
            self.meter.read_value(OAD, quiet=True)
        result = self.meter.read_values([OAD, '00200401'], quiet=True)
        self.assertIsInstance(result[OAD], p.ReadError)
        self.assertIsInstance(result['00200401'], p.ReadError)

    def test_session_freeze_conversion_preserves_each_row(self):
        rows = [dict(seq=1, stamp=STAMP, values={OAD: (21, 9973)}),
                dict(seq=2, stamp=STAMP, values={OAD: (21, 10000)})]
        with patch.object(self.meter, 'read_record', return_value=rows):
            converted = self.meter.read_record_values(2, [OAD], quiet=True)
        self.assertEqual([row['values'][OAD] for row in converted],
                         [Decimal('0.9973'), Decimal('1.0000')])
        self.assertEqual([row['seq'] for row in converted], [1, 2])
        self.assertEqual([row['stamp'] for row in converted], [STAMP, STAMP])
        with patch.object(self.meter, 'read_record', return_value=[]):
            with self.assertRaisesRegex(p.ReadError, '未找到'):
                self.meter.read_value(OAD, freeze=2, stamp=STAMP, quiet=True)

    def test_inverse_writes_and_mixed_scales(self):
        self.assertIsNone(p.convert_object('202C0200',(0,None)))
        self.assertEqual(p.encode_object('202C0200',None,(0,None)),(0,None))
        self.assertEqual(self.meter.write_value(OAD,Decimal('1.2345'),quiet=True),0)
        self.assertEqual(p.decode_request(self.meter.ser.tx[-1]['apdu'])['value'],(21,12345))
        self.assertEqual(self.meter.write_value('202C0200',[Decimal('1.25'),3],type_tag=2,quiet=True),0)
        self.assertEqual(p.decode_request(self.meter.ser.tx[-1]['apdu'])['value'],self.fields['202C0200'])
        with self.assertRaises(p.ProtocolError):self.meter.write_value(OAD,Decimal('1.23456'),quiet=True)
        template=(2,[(1,[(6,123)]),(1,[(6,4567)]),(1,[(2,[(17,99),(17,99),(17,99)])])])
        converted=p.convert_object('401A0200',template)
        self.assertEqual(converted[0],[Decimal('1.23')])
        self.assertEqual(converted[1],[Decimal('0.4567')])
        self.assertEqual(converted[2],[[99,99,99]])
        self.assertEqual(p.encode_object('401A0200',converted,template),template)
        self.assertEqual(p.convert_object('06100800',(2,[(6,12),(21,1234),(21,5678)])),
                         [Decimal('.12'),Decimal('.1234'),Decimal('.5678')])

    def test_record_and_road_conversion(self):
        def respond(ser,frame):
            req=p.decode_request(frame['apdu'])
            if req['operation'].startswith('read_record'):
                columns=['20230200','20210200',OAD]
                value=record()
                if req['rcsd'][0][0]==1:
                    value=dict(oad='50020200',csds=req['rcsd'],rows=[{'50020200':(2,[(21,12345)])}])
                return [response_frame(dict(service_code=0x85,kind=3,piid=req['piid'],**value))]
            return [response_frame(dict(service_code=0x85,kind=req['kind'],piid=req['piid'],values={'00100500':(89,(-4,33))}))]
        meter=session(respond)
        self.assertEqual(meter.read_record_values(2,[OAD],quiet=True)[0]['values'][OAD],Decimal('1.2345'))
        self.assertEqual(meter.read_record(2,[OAD],quiet=True)[0]['values'][OAD],(21,12345))
        result=meter.read_records_values('50020200',rcsd=[(1,(int('50020200',16),[int(OAD,16)]))],quiet=True)
        self.assertEqual(result['rows'][0]['50020200'],{OAD:Decimal('1.2345')})


class Extended(unittest.TestCase):
    def test_kilobyte_frame_and_extended_address(self):
        # 手工计算长度/CRC，不通过encode_frame建立预期报文。
        address = bytes.fromhex('05111111111111A1')
        payload = bytes(1000 - 7 - len(address))
        header = b'\x01\x40\x43' + address
        body = header + p.crc_x25(header).to_bytes(2, 'little') + payload
        wire = b'\x68' + body + p.crc_x25(body).to_bytes(2, 'little') + b'\x16'
        self.assertEqual(p.encode_frame(payload, address, length_unit=1000), wire)
        self.assertEqual(p.decode_frame(wire)['apdu'], payload)
        self.assertEqual(p.frame_length(0x7FFF), 16383000)
        with self.assertRaises(p.ProtocolError): p.frame_length(0x8001)
        with self.assertRaises(p.ProtocolError): p.encode_frame(b'a',address,length_unit=1000)
        target = p.encode_address('12345', logic=200, client=0)
        self.assertEqual(target, bytes.fromhex('23C85F341200'))
        self.assertEqual(p.encode_address('123456'), bytes.fromhex('02563412A1'))
        self.assertEqual(p.decode_address(target)['server'], bytes.fromhex('5F3412'))
        self.assertTrue(p.address_matches(p.encode_address('12AAA',logic=200,client=0,address_type=1),target))
        self.assertFalse(p.address_matches(p.encode_address('13AAA',logic=200,client=0,address_type=1),target))
        self.assertTrue(p.address_matches(p.encode_address('',address_type=3),chip_addr()))
        for n in (0,4095):
            self.assertEqual(p.decode_frame(p.encode_segment(b'x',address,3,n))['segment'],(3,n))
        with self.assertRaises(p.ProtocolError):p.encode_segment(b'x',address,3,4096)

    def test_link_acd_and_actual_direction(self):
        raw = bytes.fromhex('01C100003C') + DATE
        self.assertEqual(p.encode_request('link',0xC1,link=dict(type=0,heartbeat=60,stamp=DATE)),raw)
        self.assertEqual(p.decode_request(raw)['piid_raw'],0xC1)
        with self.assertRaises(p.ProtocolError):p.encode_request('read',0x41,OAD)
        meter = session(lambda *_: [])
        meter.ser.feed([p.encode_frame(raw,chip_addr(),0x81)])
        request = meter.receive_link(quiet=True)
        meter.acknowledge_link(request,quiet=True)
        self.assertEqual(meter.ser.tx[-1]['ctrl'],1)
        response = p.decode_response(meter.ser.tx[-1]['apdu'])
        self.assertEqual(response['piid_raw'],0x81)
        self.assertEqual(response['request_time'],tuple(DATE))
        def respond(ser,frame):
            req=p.decode_request(frame['apdu'])
            return [p.encode_frame(p.encode_response(dict(service_code=0x81,piid=req['piid'],result=128,
                request_time=DATE,receive_time=DATE,response_time=DATE)),chip_addr(),1)]
        meter=session(respond)
        self.assertEqual(meter.link(quiet=True)['result'],128)
        self.assertEqual(meter.ser.tx[-1]['ctrl'],0x81)

    def test_all_proxy_wire_vectors(self):
        tsa=bytes.fromhex('0011')
        fields=(0,int(OAD,16))
        val=(21,7)
        # TSA长度+TSA；电量为long64-unsigned。每个预期字段按协议独立拼写。
        t='020011'; o=OAD; v='150000000000000007'
        req_common='000A01'+t+'000501'
        res_common='01'+t+'01'
        cases=[('read',dict(timeout=10,servers=[dict(tsa=tsa,timeout=5,items=[OAD])]),
                req_common+o,res_common+o+'01'+v),
               ('record',dict(timeout=10,tsa=tsa,oad='50020200',rsd=(9,1),rcsd=[fields]),
                '000A'+t+'5002020009010100'+o,t+'500202000100'+o+'0101'+v)]
        for kind,name in ((3,'write'),(4,'write_then_read'),(5,'action'),(6,'action_then_read')):
            entry=dict(oad=OAD,value=val)
            rq=req_common+o+v
            rp=res_common+o+'00'
            if kind in (5,6):rp+='010600000009'
            if kind in (4,6):
                entry.update(read_oad=OAD,delay=1)
                rq+=o+'01';rp+=o+'01'+v
            cases.append((name,dict(timeout=10,servers=[dict(tsa=tsa,timeout=5,items=[entry])]),rq,rp))
        cases.extend([
            ('transparent',dict(oad='F2010201',comdcb=(3,0,8,1,0),frame_timeout=10,byte_timeout=5,data=b'abc'),
             'F20102010300080100000A000503616263','F20102010103616263'),
            ('internal',dict(commands=[dict(logic=2,frame_timeout=10,byte_timeout=5,data=b'abc')]),
             '0102000A000503616263','01020103616263')])
        for kind,(name,parameters,rq,rp) in enumerate(cases,1):
            with self.subTest(kind=kind):
                request=bytes([9,kind,1])+bytes.fromhex(rq)+b'\0'
                response=bytes([0x89,kind,1])+bytes.fromhex(rp)+b'\0\0'
                self.assertEqual(p.encode_request('proxy_'+name,1,proxy=parameters),request)
                self.assertEqual(p.encode_response(p.decode_response(response)),response)
                self.assertEqual(p.decode_request(request)['operation'],'proxy_'+name)
                def respond(ser,frame,response=response):
                    answer=bytearray(response);answer[2]=frame['apdu'][2]
                    return [p.encode_frame(answer,chip_addr(),0xC3)]
                result=session(respond).proxy(name,parameters,quiet=True)
                self.assertIsInstance(result,dict)

    def test_all_compact_proxy_wire_vectors(self):
        tsa=bytes.fromhex('0011');v='150000000000000007';o=OAD
        for kind,name in enumerate(('read','record','write','write_then_read','action','action_then_read'),1):
            parameters=dict(timeout=10,tsa=tsa)
            lead='000A020011'
            if kind==1:
                parameters['items']=[o];rq=lead+'01'+o;rp='0101'+v
            elif kind==2:
                parameters.update(oad='50020200',rsd=(9,1),rcsd=[(0,int(o,16))])
                rq=lead+'5002020009010100'+o;rp='0101'+v
            else:
                entry=dict(oad=o,value=(21,7));rq=lead+'01'+o+v;rp='0100'
                if kind in (5,6):rp+='010600000009'
                if kind in (4,6):
                    entry.update(read_oad=o,delay=1);rq+=o+'01';rp+='01'+v
                parameters['items']=[entry]
            with self.subTest(kind=kind):
                request=bytes([0x49,kind,1])+bytes.fromhex(rq)+b'\0'
                answer=bytes([0xC9,kind,1])+bytes.fromhex(rp)+b'\0\0'
                self.assertEqual(p.encode_request('compact_proxy_'+name,1,proxy=parameters),request)
                self.assertEqual(p.encode_response(p.decode_response(answer,columns=1)),answer)
                def respond(ser,frame,answer=answer):
                    raw=bytearray(answer);raw[2]=frame['apdu'][2]
                    return [p.encode_frame(raw,chip_addr(),0xC3)]
                result=session(respond).proxy(name,parameters,compact=True,quiet=True)
                self.assertIsInstance(result,dict)

    def test_compact_application_operations(self):
        def respond(ser,frame):
            req=p.decode_request(frame['apdu']);kind=req['kind'];code=req['service_code']
            if code==0x45:
                if kind in (1,2):
                    items=[(21,12345) if key==OAD else (89,(-4,33)) for key in req['oads']]
                    reply=dict(service_code=0xC5,kind=kind,piid=req['piid'],items=items)
                else:
                    reply=dict(service_code=0xC5,kind=3,piid=req['piid'],rows=[[(6,1),(28,STAMP),(21,12345)]])
            elif code==0x46:
                reply=dict(service_code=0xC6,kind=kind,piid=req['piid'],dars=[0]*len(req['items']))
            elif code==5 and kind in (1,2):
                reply=dict(service_code=0x85,kind=kind,piid=req['piid'],
                    values={key:(21,12345) if key==OAD else (89,(-4,33)) for key in req['oads']})
            else:
                reply=dict(service_code=0x85,kind=3,piid=req['piid'],**record())
            return [response_frame(reply)]
        meter=session(respond)
        self.assertEqual(meter.read_value(OAD,compact=True,quiet=True),Decimal('1.2345'))
        self.assertEqual(meter.write_value(OAD,Decimal('1.2345'),compact=True,quiet=True),0)
        self.assertEqual(meter.write_batch([(OAD,(21,7))],compact=True,quiet=True)['results'][0]['dar'],0)
        rows=meter.read_record_values(2,[OAD],compact=True,quiet=True)
        self.assertEqual(rows[0]['values'][OAD],Decimal('1.2345'))
        self.assertEqual(meter.read_records('50020200',compact=True,quiet=True)['rows'][0][OAD],(21,12345))

    def test_pending_frames_survive_bad_target(self):
        meter=session(lambda *_:[])
        report=p.decode_frame(response_frame(dict(service_code=0x88,kind=1,piid=3,values={OAD:(21,7)})))
        corrupt=p.decode_frame(p.encode_frame(b'\x85\x01\x01',chip_addr(),0xC3))
        meter.pending=[corrupt,report]
        with self.assertRaises(p.ProtocolError):meter.read(OAD,quiet=True)
        self.assertEqual(meter.receive_report(quiet=True)['values'][OAD],(21,7))


class TestSecurityProvider:
    """仅供协议测试的确定性后端，绝不替代真实SM1/加密机实现。"""
    def reset(self):pass
    def connect_request(self,connection):
        return dict(connection,authentication=(2,(b'cipher',b'sign')))
    def connect_response(self,response):return response.get('authentication')==(b'server',b'sign')
    def encrypt(self,data,factor):return bytes(x^0xA5 for x in data)
    decrypt=encrypt
    def mac(self,data,factor):return hashlib.sha256(bytes(data)+repr(factor).encode()).digest()[:4]
    def verify(self,data,mac,factor):return self.mac(data,factor)==mac


class Security(unittest.TestCase):
    def test_group_security_uses_broadcast_counter_and_target(self):
        sdk = p.Hsm('unused.dll', b'12345678', broadcast_counter=7)
        calls = []
        def call(name, *args):
            calls.append((name, args))
            return (bytes.fromhex('AABBCCDD'), b'attach', b'cipher', b'mac!')
        sdk.call = call
        context = p.SecurityContext(sdk, mode='cipher_mac', verification='sid_mac')
        meter = session(lambda *_:[], security=context)
        request = p.encode_request('write', 0, '40000200', value=(28, STAMP))
        for address, factor in ((p.encode_address('123456',address_type=2),bytes.fromhex('0000000000123456')),
                                (p.encode_address('',address_type=3),bytes.fromhex('00000000000000AA'))):
            frame = p.decode_frame(meter.send(request, address, quiet=True)[0])
            envelope = p.decode_request(frame['apdu'])
            self.assertEqual(envelope['choice'], 1)
            self.assertEqual(envelope['verification'], (0, ((0xAABBCCDD,b'attach'),b'mac!')))
            self.assertEqual(calls[-1][0], 'Obj_Meter_GetGrpBrdCstData')
            self.assertEqual(calls[-1][1][:5], (0,3,b'12345678',factor,sdk.broadcast_counter.to_bytes(4,'big')))
        self.assertEqual(sdk.broadcast_counter, 9)
        self.assertIsNone(sdk.session_key)
        sdk.broadcast_counter = 0xFFFFFFFF
        with self.assertRaises(p.SecurityError):meter.send(request,address,quiet=True)

    def test_protected_pagination_reprotects_every_request(self):
        provider = TestSecurityProvider()
        context = p.SecurityContext(provider, mode='cipher_mac', verification='sid_mac', sid=(42,b'attach'))
        context.authenticated = True
        operations = []
        def respond(ser, frame):
            envelope = p.decode_request(frame['apdu'])
            inner = provider.decrypt(envelope['payload'], context._factor)
            req = p.decode_request(inner)
            operations.append(req['operation'])
            block = 1 if req['operation'] != 'read_next' else req['block']+1
            response = dict(service_code=0x85,kind=5,piid=req['piid'],last=block==2,block=block,choice=1,
                values={OAD if block==1 else '00200401':(21,block)})
            payload = provider.encrypt(p.encode_response(response),context._factor)
            return [response_frame(dict(service_code=0x90,choice=1,payload=payload,
                verification=provider.mac(payload,context._factor)))]
        meter = session(respond,security=context)
        result = meter.exchange(p.encode_request('read_batch',0,oads=[OAD,'00200401']),quiet=True)
        self.assertEqual(result['values'], {OAD:(21,1),'00200401':(21,2)})
        self.assertEqual(operations, ['read_batch','read_next'])
        self.assertEqual(len(result['security_pages']),2)
        self.assertTrue(all(p.decode_request(p.decode_frame(frame)['apdu'])['service_code']==0x10
                            for frame in result['request_frames']))

    def test_response_protection_selected_by_server(self):
        provider = TestSecurityProvider()
        for mode, verification in (('plain', 'rn'), ('plain_mac', 'rn_mac'), ('cipher', 'sid')):
            context = p.SecurityContext(provider, mode=mode, verification=verification, sid=(42, b'a'))
            context.authenticated = True
            def respond(ser, frame):
                envelope = p.decode_request(frame['apdu'])
                inner = provider.decrypt(envelope['payload'], context._factor) if envelope['choice'] else envelope['payload']
                req = p.decode_request(inner)
                cipher = provider.encrypt(p.encode_response(normal(piid=req['piid'])), context._factor)
                return [response_frame(dict(service_code=0x90, choice=1, payload=cipher,
                    verification=provider.mac(cipher, context._factor)))]
            with self.subTest(mode=mode):
                self.assertEqual(session(respond, security=context).read(OAD, quiet=True), (21, 12345))

    def test_hsm_modes_follow_native_sdk(self):
        sdk = p.Hsm('unused.dll', b'12345678')
        sdk.session_key, sdk.host_random = b'key', b'random'
        calls = []
        def call(name, *args):
            calls.append((name, args))
            if name.endswith('GetRandHost'):
                return (b'r'*16,)
            if name.endswith('GetSessionData'):
                return (bytes(4), b'attach', b'cipher', b'mac!')
            return (b'decrypted',)
        sdk.call = call
        for service in (5, 6, 7):
            for verification in ('rn_mac', 'sid', 'sid_mac'):
                sdk.protect(bytes([service, 1, 1, 0]), 'plain_mac', verification, True)
                self.assertEqual(calls[-1][1][0], 1)
        sdk.protect(b'\x05\x01\x01\x00', 'cipher_mac', 'sid_mac', True)
        self.assertEqual(calls[-1][1][0], 3)
        sdk.protect(b'\x05\x01\x01\x00', 'plain', 'rn', False)
        self.assertEqual(sdk.unprotect(dict(choice=1,payload=b'cipher',verification=b'mac!'),
                                      'plain', 'rn', False), b'decrypted')
        self.assertEqual(calls[-1][0], 'Obj_Meter_VerifyReadData')
        self.assertEqual(calls[-1][1][1], 3)
        sdk._read_random = None
        sdk.unprotect(dict(choice=1,payload=b'cipher',verification=b'mac!'), 'cipher', 'sid', True)
        self.assertEqual(calls[-1][0], 'Obj_Meter_VerifyMeterData')
        self.assertEqual(calls[-1][1][1], 3)

    def test_authentication_rollback_survives_cleanup_failure(self):
        values = {'F1000200': (9,b'12345678'), 'F1000700': (2,[(6,1)]*3), '40010200': (9,b'123456')}
        def respond(ser,frame):
            req=p.decode_request(frame['apdu'])
            if req['operation']=='connect':
                return [response_frame(dict(service_code=0x82, piid=req['piid'],factory=b'x'*32,
                    connection={},result=0,authentication=(b'server',b'sign')))]
            return [response_frame(normal(req['oads'][0],values[req['oads'][0]],req['piid']))]
        class Bad(TestSecurityProvider):
            def connect_response(self,response):raise p.SecurityError('认证失败',99)
            def close(self):raise OSError('关闭失败')
        meter=session(respond)
        previous=(meter.security,meter._owned_security,meter.connection,meter._send_limit,meter._remote_apdu_limit)
        with patch.object(p,'Hsm',return_value=Bad()):
            with self.assertRaises(p.SecurityError) as caught:program.authenticate(meter,'unused.dll',quiet=True)
        self.assertEqual(caught.exception.status,99)
        self.assertIn('关闭失败',caught.exception.__notes__[0])
        self.assertEqual((meter.security,meter._owned_security,meter.connection,meter._send_limit,meter._remote_apdu_limit),previous)

    def test_close_cleans_all_resources_after_failure(self):
        meter=session(lambda *_:[])
        calls=[]
        def badclose():
            calls.append('serial')
            raise OSError('串口关闭失败')
        meter.ser.close=badclose
        meter.security=type('Context',(),{'reset':lambda self:calls.append('security')})()
        meter._owned_security=type('Owned',(),{'close':lambda self:calls.append('owned')})()
        with self.assertRaises(OSError):meter.close()
        self.assertEqual(calls,['serial','security','owned'])
        self.assertIsNone(meter.ser)
        self.assertIsNone(meter.security)
        self.assertIsNone(meter._owned_security)

    def test_security_read_modes_and_bad_mac(self):
        provider=TestSecurityProvider()
        for mode,verification in (('plain','rn'),('plain_mac','rn_mac'),('cipher_mac','sid_mac'),('cipher','sid')):
            context=p.SecurityContext(provider,mode=mode,verification=verification,sid=(42,b'attach'))
            context.authenticated=True
            def respond(ser,frame):
                envelope=p.decode_request(frame['apdu'])
                inner=provider.decrypt(envelope['payload'],context._factor) if envelope['choice'] else envelope['payload']
                req=p.decode_request(inner)
                data=p.encode_response(normal(piid=req['piid']))
                if mode.startswith('cipher'):data=provider.encrypt(data,context._factor)
                return [response_frame(dict(service_code=0x90,choice=int(mode.startswith('cipher')),payload=data,
                    verification=provider.mac(data,context._factor) if mode.endswith('mac') else None))]
            with self.subTest(mode=mode):
                meter=session(respond,security=context)
                self.assertEqual(meter.read(OAD,quiet=True),(21,12345))
                if mode.endswith('mac'):
                    bad=p.decode_response(p.encode_response(dict(service_code=0x90,choice=int(mode.startswith('cipher')),
                        payload=b'bad',verification=b'wrong')))
                    with self.assertRaises(p.SecurityError):context.unprotect(bad)

    def test_authentication_entry_and_rollback(self):
        provider=TestSecurityProvider()
        def respond(ser,frame):
            req=p.decode_request(frame['apdu'])
            return [response_frame(dict(service_code=0x82,piid=req['piid'],factory=b'x'*32,
                connection={},result=0,authentication=(b'server',b'sign')))]
        meter=session(respond)
        self.assertEqual(program.authenticate(meter,provider=provider,quiet=True)['result'],0)
        self.assertTrue(meter.security.authenticated)
        previous=meter.security
        class Bad(TestSecurityProvider):
            def connect_response(self,response):raise p.SecurityError('拒绝认证',99)
        with self.assertRaises(p.SecurityError) as caught:program.authenticate(meter,provider=Bad(),quiet=True)
        self.assertEqual(caught.exception.status,99)
        self.assertIs(meter.security,previous)
        self.assertTrue(previous.authenticated)

    def test_sdk_authentication_metadata_and_failure_cleanup(self):
        values={'F1000200':(9,b'12345678'),'F1000700':(2,[(6,5),(6,6),(6,7)]),
                '40010200':(9,b'123456'),'F1000A00':(9,b'server-cert'),'F1000C00':(9,b'master-cert')}
        def respond(ser,frame):
            req=p.decode_request(frame['apdu'])
            if req['operation']=='connect':
                return [response_frame(dict(service_code=0x82,piid=req['piid'],factory=b'x'*32,
                    connection={},result=0,authentication=(b'server',b'sign')))]
            return [response_frame(normal(req['oads'][0],values[req['oads'][0]],req['piid']))]
        fake=TestSecurityProvider();fake.close=lambda:None
        with patch.object(p,'Hsm',return_value=fake) as create:
            meter=session(respond)
            program.authenticate(meter,'test.dll',authentication='signature',quiet=True,
                                 endpoint=('127.0.0.1', 9000, 5))
            args=create.call_args
            self.assertEqual(args.args,('test.dll',b'12345678'))
            self.assertEqual(args.kwargs['counter'],5)
            self.assertEqual(args.kwargs['broadcast_counter'],7)
            self.assertEqual(args.kwargs['server_certificate'],b'server-cert')
            self.assertEqual(args.kwargs['endpoint'],('127.0.0.1', 9000, 5))
            self.assertIs(meter._owned_security,fake)
            meter.close()

    def test_secure_report_ack_and_authentication_refusal(self):
        provider=TestSecurityProvider();context=p.SecurityContext(provider)
        meter=session(lambda *_:[],security=context)
        apdu=p.encode_response(dict(service_code=0x88,kind=1,piid=3,values={OAD:(21,7)}))
        cipher=provider.encrypt(apdu,b'factor')
        request=p.encode_request('security',0,security=dict(choice=1,payload=cipher,
            verification=(2,(b'factor',provider.mac(cipher,b'factor')))))
        meter.ser.feed([p.encode_frame(request,chip_addr(),0x83)])
        report=meter.receive_report(quiet=True)
        self.assertEqual(report['values'][OAD],(21,7))
        meter.acknowledge_report(report,quiet=True)
        frame=meter.ser.tx[-1];ack=p.decode_response(frame['apdu'])
        self.assertEqual(frame['ctrl'],3)
        self.assertTrue(provider.verify(ack['payload'],ack['verification'],b'factor'))
        self.assertEqual(p.decode_request(ack['payload'])['operation'],'report_ack')
        context=p.SecurityContext(provider,verification='sid_mac',sid=(42,b'a'))
        with self.assertRaises(p.SecurityError):context.protect(b'abc')
        with self.assertRaises(p.ReadError) as caught:
            context.unprotect(p.decode_response(p.encode_response(dict(service_code=0x90,choice=2,dar=3))))
        self.assertEqual(caught.exception.dar,3)

    def test_esam_signature_and_symmetric_wire(self):
        calls=[]
        def exchange(command):
            calls.append(command)
            payload=bytes(range(68))
            body=b'\x90\x00'+len(payload).to_bytes(2,'big')+payload
            return b'\x55'+body+bytes([p.esam_lrc(body)])
        esam=p.Esam(exchange)
        self.assertEqual(esam.negotiate(bytes(32),bytes(4)),bytes(range(68)))
        self.assertEqual(calls[-1],p.encode_esam_command(0x81,2,data=bytes(36)))
        self.assertEqual(esam.negotiate(b'cipher',b'sign',authentication='signature'),
                         (bytes(range(48)),bytes(range(48,68))))
        self.assertEqual(calls[-1],p.encode_esam_command(0x80,2,data=b'ciphersign'))
        with self.assertRaises(p.SecurityError) as caught:
            body=b'\x69\x85\x00\x00'
            p.decode_esam_response(b'\x55'+body+bytes([p.esam_lrc(body)]))
        self.assertEqual(caught.exception.status,0x6985)

    def test_hsm_input_output_and_native_status(self):
        sdk=p.Hsm('unused.dll',b'12345678')
        sdk._process=type('Process',(),{'stdin':io.StringIO()})()
        sdk.open=lambda:sdk
        sdk.exports=('Obj_Meter_GetRandHost',)
        sdk._receive=lambda:dict(status=0,outputs=['01'*16])
        self.assertEqual(sdk.call('Obj_Meter_GetRandHost'),(b'\x01'*16,))
        sdk._receive=lambda:dict(status=3030,outputs=[])
        with self.assertRaises(p.SecurityError) as caught:sdk.call('Obj_Meter_GetRandHost')
        self.assertEqual(caught.exception.status,3030)
        with self.assertRaises(p.SecurityError):sdk.call('Obj_Meter_InitSession',0,b'12345678',bytes(4),b'\x01')
        for response in ({'outputs':[]}, {'status':0,'outputs':[]},
                         {'status':0,'outputs':['xx']}, {'status':0,'outputs':['01'*17]}):
            sdk._receive=lambda response=response:response
            with self.subTest(response=response), self.assertRaises(p.SecurityError):
                sdk.call('Obj_Meter_GetRandHost')

    def test_hsm_network_connection_and_close(self):
        worker = '''
import json, sys
connected = False
print(json.dumps(dict(ready=True, exports=['ConnectDevice','CloseDevice','Obj_Meter_GetRandHost'])), flush=True)
for line in sys.stdin:
    request = json.loads(line)
    name = request['name']
    status, outputs = 0, []
    if name == 'ConnectDevice':
        if connected or request['args'] != ['127.0.0.1','9000','5']: status = 90
        connected = True
    elif name == 'CloseDevice':
        if not connected: status = 91
        connected = False
    elif name == 'Obj_Meter_GetRandHost':
        if not connected: status = 92
        outputs = ['AA'*16]
    print(json.dumps(dict(status=status, outputs=outputs)), flush=True)
'''
        sdk = p.Hsm(__file__, b'12345678', endpoint=('127.0.0.1',9000,5), timeout=5)
        with patch.object(p, '_HSM_WORKER', worker), patch.object(sdk, 'call', wraps=sdk.call) as call:
            with sdk:
                process = sdk._process
                self.assertEqual(sdk.call('Obj_Meter_GetRandHost'),(b'\xAA'*16,))
                self.assertIs(sdk.open(),sdk)
            self.assertEqual([item.args[0] for item in call.call_args_list],
                             ['ConnectDevice','Obj_Meter_GetRandHost','CloseDevice'])
            self.assertIsNotNone(process.poll())
            self.assertTrue(process.stdin.closed and process.stdout.closed)
            self.assertIsNone(sdk._process)
            self.assertIsNone(sdk._reader)
            sdk.close()
        for endpoint in (('',9000,5), ('host',0,5), ('host',9000,0), ('host',9000)):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                p.Hsm(__file__,b'12345678',endpoint=endpoint)

    def test_hsm_timeout_aborts_worker_without_second_sdk_call(self):
        worker = '''
import json, sys, time
print(json.dumps(dict(ready=True,exports=['Obj_Meter_GetRandHost','CloseDevice'])),flush=True)
for line in sys.stdin:
    time.sleep(60)
'''
        sdk = p.Hsm(__file__,b'12345678',timeout=5)
        with patch.object(p,'_HSM_WORKER',worker):
            sdk.open()
            process = sdk._process
            sdk.timeout = 0.1
            sdk._device_connected = True
            with patch.object(sdk,'call',wraps=sdk.call) as call:
                with self.assertRaisesRegex(p.SecurityError,'调用超时'):
                    sdk.call('Obj_Meter_GetRandHost')
                self.assertEqual([item.args[0] for item in call.call_args_list],['Obj_Meter_GetRandHost'])
            self.assertIsNotNone(process.poll())
            self.assertIsNone(sdk._reader)

    def test_hsm_cleanup_preserves_original_error(self):
        sdk = p.Hsm(__file__, b'12345678')
        with patch.object(p.subprocess,'Popen',side_effect=OSError('进程启动失败')):
            with patch.object(sdk,'close',side_effect=OSError('清理失败')):
                with self.assertRaisesRegex(OSError,'进程启动失败') as caught:
                    sdk.open()
        self.assertIn('清理失败',caught.exception.__notes__[0])
        sdk.close()
        sdk.open=lambda:sdk
        with patch.object(sdk,'close',side_effect=OSError('清理失败')):
            with self.assertRaisesRegex(p.SecurityError,'认证失败') as caught:
                with sdk:
                    raise p.SecurityError('认证失败')
        self.assertIn('清理失败',caught.exception.__notes__[0])

    def test_hsm_close_attempts_all_resources(self):
        sdk = p.Hsm(__file__,b'12345678')
        calls=[]
        def kill():
            calls.append('kill')
            raise OSError('终止失败')
        process=type('Process',(),{})()
        process.stdin,process.stdout=io.StringIO(),io.StringIO()
        process.kill=kill
        process.wait=lambda timeout:calls.append(('wait',timeout))
        sdk._process=process
        sdk._reader=type('Reader',(),{'shutdown':lambda self,**kw:calls.append(('reader',kw))})()
        sdk._device_connected=True
        def close_device(name):
            calls.append(name)
            raise p.SecurityError('SDK关闭失败',99)
        sdk.call=close_device
        with self.assertRaises(p.SecurityError) as caught:sdk.close()
        self.assertEqual(caught.exception.status,99)
        self.assertEqual(calls,['CloseDevice','kill',('wait',5),
                                ('reader',{'wait':False,'cancel_futures':True})])
        self.assertTrue(process.stdin.closed and process.stdout.closed)
        self.assertIsNone(sdk._process)
        self.assertIsNone(sdk.session_key)


class ProtocolBoundary(unittest.TestCase):
    def test_protocol_has_no_firmware_catalog(self):
        for name in ('FIRMWARE_TABLES', 'FIRMWARE_SCHEMAS', 'EVENT_DEFINITIONS',
                     'OBJECT_DEFINITIONS', 'METHOD_DEFINITIONS', 'firmware_definitions'):
            self.assertFalse(hasattr(p, name), name)

    def test_numeric_composition_allows_unknown_objects(self):
        self.assertEqual(p.compose_oad(0xFE01, 2, 255), 'FE0102FF')
        self.assertEqual(p.energy_oad(0x0220, 6, 1), '02200601')
        for args in ((-1,2,0), (65536,2,0), (1,256,0), (1,2,True)):
            with self.assertRaises(ValueError):
                p.compose_oad(*args)


class LibraryLayout(unittest.TestCase):
    def test_numeric_objects_preserve_known_addresses(self):
        from application import objects
        self.assertEqual(p.energy_oad(0x0220, 2, 1), '02200201')
        self.assertEqual(p.energy_oad(0x0220, 4, 5), '02200405')
        self.assertEqual(p.energy_oad(0x0010, 6, 1), '00100601')
        self.assertEqual(p.energy_oad(0x0010, 8, 1), '00100801')
        self.assertEqual(objects.day_table_oad(8, backup=True), '40170208')
        self.assertEqual(p.OMD_METER_CLEAR, '43000300')
        self.assertEqual(p.OMD_EVENT_CLEAR_ALL, '43000500')
        self.assertEqual(objects.event_clear_omd(p.EVENT_CODE_PROGRAMMING), '30120100')
        with self.assertRaises(ValueError):
            objects.event_code('过流')

    def test_protocol_addresses_follow_environment_switch(self):
        from common import profile
        from meterlib import p645
        from types import SimpleNamespace
        from application.mixed import commands, plc_relay
        original = profile.current()
        try:
            for af, tail, table in ((5, '111111111111A1', '111111111111'),
                                    (0x25, '222222222222A1', '222222222222')):
                profile.configure(SimpleNamespace(MANAGE_AF=af, METER_AF=af | 0x10,
                    SERVER_TAIL=bytes.fromhex(tail), TABLE_ADDR=bytes.fromhex(table)))
                address = bytes([af]) + bytes.fromhex(tail)
                self.assertEqual(p.decode_frame(p.encode_frame(b'abc'))['address'], address)
                self.assertEqual(p.ADDR_698, address)
                self.assertEqual(chip_addr('计量芯'), bytes([af | 0x10]) + bytes.fromhex(tail))
                self.assertEqual(p645.TABLE_ADDR, bytes.fromhex(table))
                self.assertEqual(commands.TABLE_ADDR, bytes.fromhex(table))
                self.assertEqual(commands.ADDR_698, address)
                self.assertEqual(commands._relay_frame('合')[5:11], bytes.fromhex(table))
                self.assertEqual(plc_relay.relay_645_frame()[5:11], bytes.fromhex(table))
                self.assertEqual(p645.read_aa80_645(1, 0, 4)[5:11], bytes.fromhex(table))
        finally:
            profile.configure(original)

    def test_protocol_without_environment(self):
        code = '''
import sys
from pathlib import Path
root=Path.cwd();sys.path[:0]=[str(root),str(root/'src')]
from common import profile
profile.set_default_source(None)
profile.clear()
from meterlib import p698,p645
assert 'project' not in sys.modules
assert p698.ADDR_698 is None and p645.TABLE_ADDR is None
address=bytes.fromhex('05111111111111A1')
frame=p698.encode_frame(p698.encode_request('read',1,'00100401'),address)
assert p698.decode_request(p698.decode_frame(frame)['apdu'])['oad']=='00100401'
assert p698.energy_oad(0x0010,6)=='00100601'
'''
        result = subprocess.run([sys.executable, '-c', code], cwd=ROOT,
                                capture_output=True, text=True, encoding='utf-8', timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_environment_has_no_protocol_or_mixed_definitions(self):
        self.assertEqual(project.CURRENT.METER_AF, 0x15)
        self.assertEqual(project.CURRENT.TABLE_ADDR, bytes.fromhex('111111111111'))
        self.assertEqual(project.CURRENT.SERVER_TAIL, bytes.fromhex('111111111111A1'))
        for key in ('EVENT_DEFINITIONS', 'FREEZE_SUBCLASS_NAME', 'RATE_MAX',
                    'DISP_SAMPLES', 'CLR_EV_DIS_ALL'):
            self.assertFalse(hasattr(project.CURRENT, key), key)
        self.assertNotIn('project.ez315_fm33a0610', sys.modules)
        self.assertEqual(len(__import__('application.objects', fromlist=['EVENT_DEFINITIONS']).EVENT_DEFINITIONS), 60)

    def test_probe_session_adoption_preserves_transaction_state(self):
        ser = Serial(lambda _, frame: [response_frame(normal(piid=p.decode_request(frame['apdu'])['piid']))])
        raw = Session.attach(ser)
        raw._piid = 17
        raw.buffer.extend(b'noise')
        raw.pending.append(p.decode_frame(response_frame(normal(piid=63))))
        raw._segments['part'] = b'data'
        raw.security = object()
        meter = Meter.attach(ser)
        self.assertIsInstance(meter, Meter)
        self.assertIs(ser._meter_session, meter)
        for key in ('buffer', 'pending', '_segments', '_lock', 'security'):
            self.assertIs(getattr(meter, key), getattr(raw, key))
        self.assertEqual(meter._piid, 17)
        self.assertIs(Session.attach(ser), meter)
        self.assertIs(Meter.attach(ser), meter)
        meter.security = None
        self.assertEqual(meter.read(OAD, quiet=True), (21, 12345))

    def test_configured_freeze_raw_and_engineering_routes(self):
        meter = Meter()
        config = [(1, OAD, 3)]
        raw_rows = [{'seq': 1, 'stamp': STAMP, 'values': {OAD: (21, 12345)}}]
        with patch.object(meter, 'read_record', return_value=raw_rows) as raw, \
             patch.object(meter, 'read_values', return_value={OAD: Decimal('1.2345')}) as values, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(configured_records(meter, '管理芯', 2, config, STAMP, raw=True),
                             {OAD: (21, 12345)})
            values.assert_not_called()
            raw.assert_called_once_with(2, [OAD], chip='管理芯', stamp=STAMP)
            self.assertEqual(configured_records(meter, '管理芯', 2, config, STAMP),
                             {OAD: Decimal('1.2345')})
            values.assert_called_once_with([OAD], chip='管理芯', freeze=2, stamp=STAMP)

    def test_instant_trigger_preserves_wire_and_device_dar(self):
        for dar in (0, 6):
            def respond(_, frame):
                req = p.decode_request(frame['apdu'])
                self.assertEqual(req['operation'], 'action')
                self.assertEqual(req['oad'], '50000300')
                self.assertEqual(req['value'], (0x12, 0))
                self.assertEqual(frame['address'], chip_addr())
                # 原脚本已验证的APDU，仅事务PIID由会话递增。
                self.assertEqual(frame['apdu'][:2] + bytes([3]) + frame['apdu'][3:],
                                 bytes.fromhex('07 01 03 50 00 03 00 12 00 00 00'))
                return [response_frame(dict(service_code=0x87, kind=1, piid=req['piid'],
                                            omd=req['oad'], dar=dar))]
            self.assertEqual(trigger_instant(session(respond), quiet=True), dar)

    def test_all_slots_reads_actual_rate_count_current_and_frozen(self):
        keys = ['001004' + f'{index:02X}' for index in range(1, 14)]
        fields = {key: (21, index * 10000) for index, key in enumerate(keys, 1)}
        fields.update({'400C0204': (17, 12), '00100500': (89, (-4, 33))})
        requests = []
        def respond(_, frame):
            req = p.decode_request(frame['apdu'])
            requests.append(req)
            if req['operation'] == 'read_record':
                columns = [f'{value:08X}' for kind, value in req['rcsd']]
                row = {'20230200': (6, 1), '20210200': (28, STAMP)} | fields
                return [response_frame(dict(service_code=0x85, kind=3, piid=req['piid'],
                    oad=req['oad'], csds=req['rcsd'], rows=[{key: row[key] for key in columns}]))]
            return [response_frame(normal(kind=req['kind'], piid=req['piid']) |
                                   {'values': {key: fields[key] for key in req['oads']}})]
        meter = session(respond)
        expected = {key: Decimal(index) for index, key in enumerate(keys, 1)}
        self.assertEqual(meter.read_values([OAD], slots='all', quiet=True), expected)
        requests.clear()
        self.assertEqual(meter.read_values([OAD], slots='all', freeze=2, stamp=STAMP, quiet=True), expected)
        self.assertIn('400C0204', requests[0]['oads'])
        record_requests = [req for req in requests if req['operation'] == 'read_record']
        self.assertEqual(len(record_requests), 3)
        self.assertEqual([f'{value:08X}' for req in record_requests for kind, value in req['rcsd']
                          if value not in (0x20230200, 0x20210200)], keys)

    def test_harmonic_abnormal_number_and_refusal_are_preserved(self):
        abnormal = 2409029976457216
        fields = {'02200401': (21, abnormal), '02200500': (89, (-4, 33)),
                  '02100401': p.ReadError('对象不存在', 6), '02100500': (89, (-4, 33))}
        def respond(_, frame):
            req = p.decode_request(frame['apdu'])
            return [response_frame(normal(kind=req['kind'], piid=req['piid']) |
                                   {'values': {key: fields[key] for key in req['oads']}})]
        meter = session(respond)
        self.assertEqual(meter.read('02200401', quiet=True), (21, abnormal))
        values = meter.read_values(['02200401', '02100401'], quiet=True)
        self.assertEqual(values['02200401'], Decimal('240902997645.7216'))
        self.assertEqual(values['02100401'].dar, 6)

    def test_pure_scripts_do_not_load_mixed_debug_or_judgment(self):
        code = '''
import runpy,sys
from pathlib import Path
from unittest.mock import patch
root=Path.cwd();sys.path[:0]=[str(root),str(root/'src')]
from meterlib import transport
with patch.object(transport,'open_com',side_effect=AssertionError('import opened hardware')):
    runpy.run_path(sys.argv[1],run_name='_offline_script')
bad=[key for key in sys.modules if key=='common.judge' or key=='swdbg' or key.startswith(('swdbg.','application.mixed'))]
assert not bad,bad
'''
        paths = sorted((ROOT / 'project/tests_com').glob('_test_*.py'))
        self.assertTrue(paths, '未发现纯串口脚本')
        self.assertTrue({'_test_1_1_energy.py', '_test_1_2_energy_mirror.py',
            '_test_1_3_energy_digits.py', '_test_2_1_clock_sync.py',
            '_test_3_1_rate_slots.py', '_test_4_1_immediate_freeze.py',
            '_test_5_1_overcurrent.py', '_test_6_1_clear_meter.py',
            '_test_6_2_clear_event.py'} <= {path.name for path in paths})
        for path in paths:
            with self.subTest(script=path.name):
                result = subprocess.run([sys.executable, '-c', code, str(path)], cwd=ROOT,
                                        capture_output=True, text=True, encoding='utf-8', timeout=20)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class EventTools(unittest.TestCase):
    def setUp(self):
        from application import events
        self.events = events
        self.fields = {'30050501': (5, 600000), '30050502': (17, 60),
                       '30050200': (1, [(81, int(OAD, 16))]),
                       '30050B00': (22, 1), '30050C00': (3, True),
                       '30130400': (6, 7), '30050300': (1, [(6, 3), (6, 0), (6, 0)]),
                       '40000200': (28, STAMP), '00100500': (89, (-4, 33))}
        self.reject = 0
        self.timeout_write = False
        self.mismatch = False
        def respond(ser, frame):
            req = p.decode_request(frame['apdu'])
            operation = req['operation']
            if operation in ('read', 'read_batch'):
                keys = [req['oad']] if operation == 'read' else req['oads']
                return [response_frame(dict(service_code=0x85, kind=req['kind'],
                    piid=req['piid'], values={key: self.fields.get(key, p.ReadError('未定义', 4))
                                              for key in keys}), frame['address'])]
            if operation == 'write':
                if self.timeout_write:
                    return []
                if self.reject == 0 and not self.mismatch:
                    self.fields[req['oad']] = req['value']
                return [response_frame(dict(service_code=0x86, kind=1, piid=req['piid'],
                    oad=req['oad'], dar=self.reject), frame['address'])]
            if operation == 'action':
                return [response_frame(dict(service_code=0x87, kind=1, piid=req['piid'],
                    omd=req['oad'], dar=self.reject), frame['address'])]
            if operation == 'read_record':
                csds = req['rcsd'] or [(0, int(OAD, 16))]
                rows = [{OAD: (21, 12345)}] if req['rsd'][1] == 1 else []
                return [response_frame(dict(service_code=0x85, kind=3, piid=req['piid'],
                    oad=req['oad'], csds=csds, rows=rows), frame['address'])]
            raise AssertionError(req)
        self.meter = session(respond)

    def requests(self, operation):
        return [req for frame in self.meter.ser.tx
                if (req := p.decode_request(frame['apdu']))['operation'] == operation]

    def test_configuration_scaling_and_existing_reader(self):
        from application.configs import read_config
        result = self.events.read_event_config(self.meter, 0x5, quiet=True)
        self.assertEqual(result['raw']['30050501'], (5, 600000))
        self.assertEqual(result['values']['30050501'], Decimal('60.0000'))
        self.assertEqual(result['units']['30050501'], 'A')
        self.assertEqual(result['values']['30050502'], 60)
        self.assertEqual(read_config(self.meter, 'event', '30050501', quiet=True),
                         {'30050501': Decimal('60.0000')})
        self.assertEqual(self.events.read_overcurrent_config(self.meter, quiet=True),
                         {'30050501': Decimal('60.0000'), '30050502': 60})

    def test_configuration_write_wire_and_readback(self):
        result = self.events.write_event_config(self.meter, 0x3005,
            {'current_lower': Decimal('12.3456'), 'delay': 5}, quiet=True)
        writes = self.requests('write')
        self.assertEqual([r['value'] for r in writes], [(5, 123456), (17, 5)])
        self.assertEqual(writes[0]['time_tag'], (STAMP, (1, 1)))
        self.assertTrue(all(row['matches'] for row in result['writes']))
        self.assertTrue(all(row['operation']['data']['request_frame'] for row in result['writes']))

    def test_configuration_controls_and_raw(self):
        result = self.events.write_event_config(self.meter, 5,
            {'associated': [int('00200401', 16)], 'enabled': False, 'report': 2}, quiet=True)
        self.assertTrue(all(row['matches'] for row in result['writes']))
        self.assertEqual(self.requests('write')[0]['value'], (1, [(81, int('00200401', 16))]))
        self.assertEqual(self.requests('write')[1]['value'], (3, False))
        result = self.events.write_event_config(self.meter, 5,
            {'30050502': (17, 8)}, raw=True, timetag=False, quiet=True)
        self.assertTrue(result['writes'][0]['matches'])
        self.assertIsNone(self.requests('write')[-1]['time_tag'])

    def test_configuration_prevalidation(self):
        for values in ({'current_lower': 12, 'delay': 256},
                       {'current_lower': Decimal('1.23456')},
                       {'current_lower': 12, '30110601': 2},
                       {'current_lower': 12, '30050501': 13}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.events.write_event_config(self.meter, 5, values, quiet=True)
        self.assertEqual(self.requests('write'), [])

    def test_configuration_rejection_timeout_and_mismatch(self):
        self.reject = 20
        result = self.events.write_event_config(self.meter, 5,
            {'current_lower': 12, 'delay': 5}, quiet=True)
        self.assertEqual(result['writes'][0]['operation']['data']['dar'], 20)
        self.assertIsNone(result['writes'][1]['operation'])
        self.reject, self.timeout_write = 0, True
        result = self.events.write_event_config(self.meter, 5, {'delay': 5},
            timeout=0.05, quiet=True)
        self.assertFalse(result['writes'][0]['operation']['ok'])
        self.assertEqual(len(self.requests('write')), 2)
        self.timeout_write, self.mismatch = False, True
        result = self.events.write_event_config(self.meter, 5,
            {'current_lower': 12, 'delay': 5}, quiet=True)
        self.assertFalse(result['writes'][0]['matches'])
        self.assertIsNone(result['writes'][1]['operation'])

    def test_definition_counts_and_rejections(self):
        self.assertEqual(len(self.events.event_codes()), 60)
        self.assertNotIn(0x0C, self.events.event_codes())
        self.assertEqual(self.events.event_definition(0x3B)['record_oad'], '303B0600')
        copied = self.events.event_definition(5)
        copied['config']['delay']['oad'] = 'bad'
        self.assertEqual(self.events.event_definition(5)['config']['delay']['oad'], '30050502')
        self.assertEqual(self.events.read_event_count(self.meter, 0x13, quiet=True)['data'], (6, 7))
        phase = self.events.read_event_count(self.meter, 5, quiet=True)
        self.assertEqual(phase['oad'], '30050300')
        self.assertEqual(phase['value'], [3, 0, 0])
        rejected = self.events.read_event_count(self.meter, 0x30, quiet=True)
        self.assertFalse(rejected['ok'])
        self.assertEqual(rejected['dar'], 4)

    def test_records_raw_retained_and_snapshot(self):
        result = self.events.read_event_records(self.meter, 5, quiet=True)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]['data']['rows'][0][OAD], (21, 12345))
        self.assertEqual(result[0]['converted']['data']['rows'][0][OAD], Decimal('1.2345'))
        self.assertEqual(self.requests('read_record')[0]['oad'], '30050700')
        snapshot = self.events.read_event_snapshot(self.meter, 5, positions=1)
        self.assertEqual(snapshot['records'][0]['data']['rows'][0][OAD], (21, 12345))
        self.assertNotIn('converted', snapshot['records'][0])
        self.assertEqual(len(self.events.read_event_records(self.meter, 5, positions=2,
            start=2, convert=False, stop_on_empty=False, quiet=True)), 2)

    def test_road_null_errors_and_raw_preserved(self):
        from copy import deepcopy
        response = dict(csds=[(0, int('20220200', 16)),
            (1, (int('30050700', 16), [int(OAD, 16)]))], rows=[
                {'20220200': (6, 2), '30050700': (2, [(21, 12345)])},
                {'20220200': (0, None), '30050700': (0, None)},
                {'20220200': (6, 3), '30050700': (2, [])},
                {'30050700': (0, None)},
                {'20220200': (6, 4), '30050700': p.ReadError('拒绝读取', 20)}])
        original = deepcopy(response)
        result = self.meter.convert_record_values(response, quiet=True)
        self.assertEqual(response['csds'], original['csds'])
        self.assertEqual(response['rows'][:4], original['rows'][:4])
        self.assertIs(response['rows'][4]['30050700'], result['rows'][4]['30050700'])
        self.assertEqual(result['rows'][0]['30050700'], {OAD: Decimal('1.2345')})
        self.assertIsNone(result['rows'][1]['30050700'])
        self.assertIsNone(result['rows'][1]['20220200'])
        self.assertIsInstance(result['rows'][2]['30050700'], p.ProtocolError)
        self.assertIsInstance(result['rows'][3]['20220200'], p.ProtocolError)
        self.assertEqual(result['rows'][4]['30050700'].dar, 20)

    def test_overcurrent_wrapper_keeps_existing_rows(self):
        fields = {'20220200': (6, 2), '201E0200': (28, STAMP),
                  '20200200': (0, None)}
        fields.update({key: (21, 12345) for key in self.events.OVER_CURRENT_COLUMNS[3:]})
        response = dict(csds=[(0, int(key, 16)) for key in fields], rows=[dict(fields)])
        self.fields.update({p.metadata_oad(key): (89, (-4, 33))
                            for key in self.events.OVER_CURRENT_COLUMNS[3:]})
        with patch.object(self.meter, 'read_records', return_value=response):
            rows = self.events.read_overcurrent_records(self.meter, positions=1, quiet=True)
        self.assertEqual(rows[0]['raw'], fields)
        self.assertEqual(rows[0]['seq'], (6, 2))
        self.assertEqual(rows[0]['occur'], (28, STAMP))
        self.assertEqual(rows[0]['end'], (0, None))
        self.assertIsNone(rows[0]['values']['20200200'])
        self.assertEqual(rows[0]['values']['00102201'], Decimal('1.2345'))
        self.assertEqual(response['rows'][0], fields)

    def test_existing_event_scripts_import_without_hardware(self):
        code = '''
import runpy,sys
from pathlib import Path
from unittest.mock import patch
root=Path.cwd();sys.path[:0]=[str(root),str(root/'src')]
from meterlib import transport
with patch.object(transport,'open_com',side_effect=AssertionError('import opened hardware')):
    runpy.run_path(sys.argv[1],run_name='_offline_script')
'''
        for name in ('_test_5_1_overcurrent.py', '_test_6_1_clear_meter.py', '_test_6_2_clear_event.py'):
            with self.subTest(script=name):
                result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code,
                    str(ROOT / 'project/tests_com' / name)], cwd=ROOT,
                    capture_output=True, text=True, encoding='utf-8', timeout=20)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_clear_commands_shared_sender_and_no_retry(self):
        from application.clearing import clear_meter_698
        self.reject = 20
        with self.assertRaises(ValueError):
            self.events.clear_all_events_698(self.meter)
        with self.assertRaises(p.SecurityError):
            clear_meter_698(self.meter, execute=True)
        self.assertEqual(self.requests('action'), [])
        result = self.events.clear_all_events_698(self.meter, execute=True)
        self.assertEqual(result['dar'], 20)
        self.events.clear_event_698(self.meter, 0x13, execute=True, timetag=False)
        requests = self.requests('action')
        self.assertEqual([(r['oad'], r['value']) for r in requests],
                         [('43000500', (0, None)), ('30130100', (15, 0))])
        self.assertEqual(requests[0]['time_tag'], (STAMP, (1, 1)))
        self.assertIsNone(requests[1]['time_tag'])


class PlcTools(unittest.TestCase):
    """标准固定报文与模拟载波串口；不连接实表。"""

    def setUp(self):
        from application import plc
        self.plc = plc
        self.requests = []
        self.dar = 0
        self.value = (p.D_Struct, [(p.D_VisibleString, 'PLC'),
                                  (p.D_COMDCB, (6, 2, 8, 1, 0))])
        self.mode = 'normal'
        self.current = bytes.fromhex('0602080100')
        self.events = []
        self.settings = dict(baudrate=9600, parity='E', bytesize=8, stopbits=1,
                             xonxoff=False, rtscts=False, dsrdtr=False,
                             timeout=0.05, write_timeout=2, inter_byte_timeout=None)
        owner = self

        def respond(serial, frame):
            request = p.decode_request(frame['apdu'])
            self.requests.append(request)
            if self.mode == 'missing':
                return []
            if request['operation'] == 'read':
                value = p.ReadError('拒绝', self.dar) if self.dar else self.value
                result = normal(request['oad'], value, request['piid'])
            else:
                result = dict(service_code=p.C_ActionResponse, kind=1,
                              piid=request['piid'], omd=request['oad'], dar=self.dar)
            wire = bytearray(response_frame(result, frame['address']))
            if self.mode == 'crc':
                wire[-2] ^= 1
            return [bytes(wire)]

        class ConfigurableSerial(Serial):
            is_open = True

            @property
            def baudrate(self):
                return owner.settings['baudrate']

            def get_settings(self):
                return dict(owner.settings)

            def apply_settings(self, settings):
                owner.events.append(('apply', dict(settings)))
                owner.settings.update(settings)

            def read(self, size):
                value = super().read(size)
                if value:
                    owner.events.append(('read', value))
                return value

        self.meter = Meter()
        self.meter.ser = ConfigurableSerial(respond)

    def test_comdcb_standard_enums_and_wire(self):
        rates = [300, 600, 1200, 2400, 4800, 7200, 9600, 19200,
                 38400, 57600, 115200, 230400, 460800]
        self.assertEqual(p.COMDCB_BAUD_RATES, dict(enumerate(rates)))
        value = p.make_comdcb(p.COMDCB_BAUD_115200, p.COMDCB_PARITY_EVEN,
                             p.COMDCB_DATA_BITS_8, p.COMDCB_STOP_BITS_1, p.COMDCB_FLOW_NONE)
        self.assertEqual(p.encode_data(p.D_COMDCB, value).hex(), '5f0a02080100')
        self.assertEqual(p.decode_data(bytes.fromhex('5f0602080100')), ((p.D_COMDCB, (6, 2, 8, 1, 0)), 6))
        for fields in ((9600, 2, 8, 1, 0), (6, 3, 8, 1, 0), (6, 2, 9, 1, 0),
                       (6, 2, 8, 0, 0), (6, 2, 8, 1, 3), (True, 2, 8, 1, 0)):
            with self.subTest(fields=fields), self.assertRaises(p.ProtocolError):
                p.make_comdcb(*fields)

    def test_configuration_uses_method128_golden_wire(self):
        result = self.plc.write_port_config(self.meter, self.current, quiet=True)
        self.assertEqual(result['dar'], 0)
        self.assertEqual(len(self.requests), 1)
        request = self.requests[0]
        self.assertEqual(request['operation'], 'action')
        self.assertEqual(request['apdu'][3:].hex(), 'f2098000020251f20902015f060208010000')
        self.assertEqual(self.plc.port_oad(2), 'F2090202')
        self.assertEqual(self.settings['baudrate'], 9600)

    def test_read_port_list_and_extra_fields(self):
        extra = (p.D_Struct, [(p.D_VisibleString, 'v2')])
        self.value[1].append(extra)
        result = self.plc.read_port_config(self.meter, quiet=True)
        self.assertEqual(result['raw'], self.value)
        self.assertEqual(result['decoded'], dict(description='PLC', comdcb=tuple(self.current), extra_fields=[extra]))
        self.assertTrue(result['tx_frames'])
        self.assertTrue(result['rx_frames'])
        self.value = (p.D_Array, [self.value])
        result = self.plc.read_ports(self.meter, quiet=True)
        self.assertEqual(result['decoded'][0]['extra_fields'], [extra])
        self.assertEqual(self.requests[-1]['oad'], 'F2090200')

    def test_null_empty_and_dar_remain_distinct(self):
        self.value = (p.D_NULL, None)
        result = self.plc.read_ports(self.meter, quiet=True)
        self.assertEqual(result['raw'], (p.D_NULL, None))
        self.assertIsNone(result['decoded'])
        self.assertIsNone(result['dar'])
        self.assertEqual(result['response_choice'], 'Data')
        self.value = (p.D_Array, [])
        self.assertEqual(self.plc.read_ports(self.meter, quiet=True)['decoded'], [])
        self.dar = 20
        result = self.plc.read_ports(self.meter, quiet=True)
        self.assertIsInstance(result['raw'], p.ReadError)
        self.assertEqual(result['dar'], 20)
        self.assertEqual(result['response_choice'], 'DAR')
        self.assertIsNone(result['error'])

    def test_schema_and_unknown_comdcb_keep_raw(self):
        self.value = (p.D_Struct, [(p.D_VisibleString, 'PLC')])
        result = self.plc.read_port_config(self.meter, quiet=True)
        self.assertEqual(result['raw'], self.value)
        self.assertIsNone(result['error'])
        self.assertEqual(result['diagnostics'][0]['kind'], 'structure')
        self.value[1].append((p.D_COMDCB, (19, 2, 8, 1, 0)))
        result = self.plc.read_port_config(self.meter, quiet=True)
        self.assertEqual(result['decoded']['comdcb'], (19, 2, 8, 1, 0))
        self.assertEqual(result['diagnostics'][0]['kind'], 'comdcb')

    def test_direct_switch_after_complete_reply_preserves_settings_and_buffer(self):
        before = dict(self.settings)
        original = self.meter.ser.apply_settings

        def apply(settings):
            self.assertEqual(self.meter.ser.in_waiting, 0)
            self.assertEqual(self.events[-1][0], 'read')
            # 模拟下一笔先到的数据，变速工具不能清空接收缓冲。
            self.meter.ser.rx.extend(b'next')
            original(settings)
        self.meter.ser.apply_settings = apply
        result = self.plc.negotiate_baud(self.meter, p.COMDCB_BAUD_115200, self.current,
                                        local_link=self.meter.ser, quiet=True)
        self.assertEqual(result['dar'], 0)
        self.assertIsNone(result['local_error'])
        self.assertEqual(result['local_change']['before'], before)
        self.assertEqual(self.settings, dict(before, baudrate=115200))
        self.assertEqual(self.meter.ser.rx, b'next')
        self.assertEqual(self.events[-1], ('apply', {'baudrate': 115200}))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0]['apdu'][3:].hex(), 'f2098000020251f20902fd5f0a0208010000')

    def test_no_implicit_pc_switch_for_external_module(self):
        result = self.plc.negotiate_baud(self.meter, p.COMDCB_BAUD_115200, self.current, quiet=True)
        self.assertEqual(result['dar'], 0)
        self.assertIsNone(result['local_change'])
        self.assertEqual(self.settings['baudrate'], 9600)
        self.assertFalse(any(event[0] == 'apply' for event in self.events))

    def test_rejection_timeout_crc_do_not_switch_or_retry(self):
        for mode, dar in (('normal', 16), ('missing', 0), ('crc', 0)):
            self.mode, self.dar = mode, dar
            self.requests.clear()
            with self.subTest(mode=mode):
                result = self.plc.negotiate_baud(self.meter, p.COMDCB_BAUD_115200, self.current,
                                                local_link=self.meter.ser, quiet=True, timeout=0.03)
                self.assertEqual(len(self.requests), 1)
                self.assertEqual(self.settings['baudrate'], 9600)
                self.assertIsNone(result['local_change'])
                if mode == 'normal':
                    self.assertEqual(result['dar'], 16)
                    self.assertIsNone(result['error'])
                else:
                    self.assertIsNone(result['dar'])
                    self.assertIsNotNone(result['error'])
                    self.assertTrue(result['tx_frames'])
                    if mode == 'crc':
                        self.assertTrue(result['transaction']['validation_errors'])

    def test_local_failure_keeps_remote_success_and_actual_settings(self):
        def fail(settings):
            raise OSError('串口驱动拒绝变速')
        self.meter.ser.apply_settings = fail
        result = self.plc.negotiate_baud(self.meter, p.COMDCB_BAUD_115200, self.current,
                                        local_link=self.meter.ser, quiet=True)
        self.assertEqual(result['dar'], 0)
        self.assertIsNone(result['error'])
        self.assertEqual(result['local_error']['type'], 'OSError')
        self.assertEqual(result['local_change']['after']['baudrate'], 9600)
        self.assertEqual(len(self.requests), 1)

    def test_invalid_local_configuration_fails_before_transmission(self):
        for change in ({'baudrate': 19200}, {'parity': 'N'}, {'xonxoff': True}):
            before = dict(self.settings)
            self.settings.update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.plc.negotiate_baud(self.meter, p.COMDCB_BAUD_115200, self.current,
                                        local_link=self.meter.ser, quiet=True)
            self.settings = before
        for flag, value in (('raw_com', True), ('transport_kind', 'ble'), ('is_open', False)):
            setattr(self.meter.ser, flag, value)
            with self.subTest(flag=flag), self.assertRaises((TypeError, RuntimeError)):
                self.plc.negotiate_baud(self.meter, p.COMDCB_BAUD_115200, self.current,
                                        local_link=self.meter.ser, quiet=True)
            delattr(self.meter.ser, flag)
        for index in (0, 0xFD, -1, 256, True):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.plc.port_oad(index)
        with self.assertRaises(ValueError):
            self.plc.negotiate_baud(self.meter, p.COMDCB_BAUD_ADAPTIVE, self.current,
                                    local_link=self.meter.ser, quiet=True)
        self.assertEqual(self.requests, [])

    def test_pyserial_loopback_retains_receive_data(self):
        import serial
        from meterlib import transport
        with serial.serial_for_url('loop://', baudrate=9600, parity='E', timeout=0.1) as link:
            link.write(b'pending')
            result = transport.set_baudrate(link, 115200)
            self.assertEqual(link.read(7), b'pending')
            self.assertEqual(result['after'], dict(result['before'], baudrate=115200))

    def test_flush_failure_keeps_settings_evidence(self):
        from meterlib import transport
        def fail():
            raise OSError('发送队列排空失败')
        self.meter.ser.flush = fail
        with self.assertRaises(OSError) as raised:
            transport.set_baudrate(self.meter.ser, 115200)
        self.assertEqual(raised.exception.serial_change['before'], self.settings)
        self.assertEqual(raised.exception.serial_change['after'], self.settings)
        self.assertFalse(any(event[0] == 'apply' for event in self.events))

    def test_malformed_axdr_retains_received_bytes_and_offset(self):
        captured = []
        def respond(serial, frame):
            request = p.decode_request(frame['apdu'])
            apdu = bytes([0x85, 1, request['piid']]) + bytes.fromhex('F20902000101017F0000')
            wire = p.encode_frame(apdu, frame['address'], 0xC3)
            captured.append((apdu, wire))
            return [wire]
        result = self.plc.read_ports(session(respond), quiet=True)
        self.assertEqual(result['error']['type'], 'ProtocolError')
        self.assertIsNone(result['dar'])
        self.assertEqual(result['response_apdu'], captured[0][0])
        self.assertEqual(result['rx_frames'], [captured[0][1]])
        self.assertEqual(result['diagnostics'][0]['type_tag'], 0x7F)
        self.assertEqual(result['diagnostics'][0]['data_offset'], 10)


class BluetoothTools(unittest.TestCase):
    """标准参数报文、WinRT采集和模拟GATT，禁止连接真实设备。"""

    def setUp(self):
        from application import bluetooth
        self.bt = bluetooth
        self.requests = []
        self.value = (p.D_Array, [])
        self.dar = 0
        self.apply_writes = False
        self.read_dar = None

        def respond(serial, frame):
            request = p.decode_request(frame['apdu'])
            self.requests.append(request)
            if request['operation'] == 'read':
                dar = self.dar if self.read_dar is None else self.read_dar
                value = p.ReadError('拒绝', dar) if dar else self.value
                response = normal(request['oad'], value, request['piid'])
            else:
                if request['operation'] == 'write' and self.apply_writes and self.dar == 0:
                    self.value = request['value']
                response = dict(service_code=request['service_code'] + 0x80, kind=1,
                    piid=request['piid'], dar=self.dar,
                    **{('oad' if request['operation'] == 'write' else 'omd'): request['oad']})
            return [response_frame(response, frame['address'])]
        self.meter = session(respond)

    def test_standard_action_golden_payloads(self):
        bt = self.bt
        self.assertEqual(bt.set_enabled(self.meter, True)['dar'], 0)
        self.assertEqual(self.requests[-1]['apdu'][3:].hex().upper(), 'F20B03000202110111FF00')
        bt.set_enabled(self.meter, False)
        self.assertEqual(self.requests[-1]['value'], (2, [(17, 1), (17, 0)]))
        bt.reset_port(self.meter)
        self.assertEqual(self.requests[-1]['value'], (81, int(p.OAD_BLE_PORT, 16)))
        bt.update_password(self.meter, '123456')
        self.assertEqual(self.requests[-1]['apdu'][3:].hex().upper(), 'F20B8100020251F20B02010A0631323334353600')
        for pulse in (p.BLE_PULSE_ACTIVE, p.BLE_PULSE_EXIT):
            bt.configure_calibration(self.meter, pulse, bytes.fromhex('123456789999'), [2402, 2426, 2480])
            value = self.requests[-1]['value']
            self.assertEqual(len(value[1]), 6)
            self.assertEqual(value[1], [(81, int(p.OAD_BLE_PORT, 16)), (22, pulse), (17, 2),
                (17, p.BLE_POWER_0_DBM), (9, bytes.fromhex('123456789999')),
                (1, [(18, 2402), (18, 2426), (18, 2480)])])

    def test_configure_port_golden_payload_and_action_optional_data(self):
        result = self.bt.configure_port(self.meter, 'meter', 'C11CBE991DEF', quiet=True)
        self.assertEqual(result['dar'], 0)
        self.assertEqual(self.requests[-1]['apdu'][3:].hex().upper(),
            'F20B7F00020251F20B020102020A056D657465720906C11CBE991DEF00')
        self.assertEqual(len(self.requests), 1)

        value = (p.D_Struct, [(p.D_Unsigned, 1), (p.D_OctetString, b'actual')])
        def respond(serial, frame):
            request = p.decode_request(frame['apdu'])
            return [response_frame(dict(service_code=0x87, kind=1, piid=request['piid'],
                omd=request['oad'], dar=0, data=value), frame['address'])]
        result = self.bt.reset_port(session(respond), quiet=True)
        self.assertEqual(result['raw'], value)
        self.assertEqual(result['response']['data'], value)
        self.assertEqual(result['response_choice'], 'DAR')

    def test_malformed_axdr_keeps_inner_offset_apdu_and_received_frame(self):
        for data, offset, tag in ((b'\x01\x01\x7F', 10, 0x7F),
                                  (b'\x01\x01\x12\x01', 10, p.D_LongUnsigned),
                                  (b'\x01\x01\x0A\x01\xFF', 10, p.D_VisibleString)):
            captured = []
            def respond(serial, frame):
                request = p.decode_request(frame['apdu'])
                apdu = bytes([0x85, 1, request['piid']]) + p.oad_bytes(request['oad']) + b'\x01' + data + b'\x00\x00'
                # 截断整型用APDU末尾，避免尾随标记补足缺字节。
                if tag == p.D_LongUnsigned:
                    apdu = apdu[:-2]
                wire = p.encode_frame(apdu, frame['address'], 0xC3)
                captured.append((apdu, wire))
                return [wire]
            with self.subTest(tag=tag):
                result = self.bt.read_modules(session(respond), quiet=True)
                self.assertEqual(result['error']['type'], 'ProtocolError')
                self.assertIsNone(result['dar'])
                self.assertIsNone(result['response_choice'])
                diagnostic = result['diagnostics'][0]
                self.assertEqual(diagnostic['data_offset'], offset)
                self.assertEqual(diagnostic['type_tag'], tag)
                self.assertEqual(diagnostic['input_bytes'], captured[0][0])
                self.assertEqual(result['response_apdu'], captured[0][0])
                self.assertEqual(result['rx_frames'], [captured[0][1]])
                if tag == p.D_LongUnsigned:
                    self.assertEqual(diagnostic['required_size'], 2)
                    self.assertEqual(diagnostic['available_size'], 1)

    def test_missing_partial_and_corrupt_responses_keep_transport_evidence(self):
        for mode in ('missing', 'partial', 'crc'):
            captured = []
            def respond(serial, frame):
                request = p.decode_request(frame['apdu'])
                wire = bytearray(response_frame(normal(request['oad'], (p.D_Array, []), request['piid']), frame['address']))
                if mode == 'missing':
                    return []
                if mode == 'partial':
                    wire = wire[:8]
                else:
                    wire[-2] ^= 1
                captured.append(bytes(wire))
                return [wire]
            with self.subTest(mode=mode):
                result = self.bt.read_modules(session(respond), quiet=True, timeout=0.03)
                trace = result['transaction']
                self.assertIsNotNone(result['error'])
                self.assertIsNone(result['dar'])
                self.assertIsNone(result['response_apdu'])
                self.assertEqual(len(trace['tx_attempts']), 1)
                self.assertTrue(trace['tx_attempts'][0]['completed'])
                self.assertTrue(result['tx_frames'][0].startswith(b'\xFE'*4+b'\x68'))
                self.assertEqual(result['rx_frames'], [])
                self.assertEqual(b''.join(v['data'] for v in trace['rx_chunks']), b''.join(captured))
                if mode == 'partial':
                    self.assertEqual(trace['partial_buffer'], captured[0])
                if mode == 'crc':
                    self.assertTrue(trace['validation_errors'])

    def test_invalid_write_counts_fail_once_and_preserve_unsent_attempt(self):
        from meterlib import transport
        from types import SimpleNamespace as N
        for count in (0, -1, None, True, 4, 1.0):
            calls = []
            def write(data):
                calls.append(bytes(data))
                return count
            with self.subTest(count=count), self.assertRaises(OSError):
                transport.write_bytes(N(write=write, flush=lambda: None), b'abc')
            self.assertEqual(calls, [b'abc'])
        meter = session(lambda *_: [])
        meter.ser.write = lambda data: 0
        result = self.bt.read_modules(meter, quiet=True)
        self.assertEqual(result['error']['type'], 'OSError')
        self.assertIsNone(result['dar'])
        self.assertEqual(result['tx_frames'], [])
        self.assertFalse(result['transaction']['tx_attempts'][0]['completed'])
        self.assertEqual(result['transaction']['stage'], 'write')

    def test_ble_has_no_serial_baud_gap_and_keeps_preamble(self):
        meter = session(lambda *_: [])
        meter.ser.transport_kind = 'ble'
        meter.ser.baudrate = 1
        meter._last_wire_end = 10**15
        frame = p.encode_frame(b'abc', chip_addr())
        with patch('meterlib.session.time.sleep') as sleep, \
             patch('meterlib.session.transport.write_bytes') as write:
            meter._send_frame(frame, '管理芯', True)
        sleep.assert_not_called()
        write.assert_called_once_with(meter.ser, b'\xFE'*4+frame, deadline=None)

    def test_utf8_repeated_names_and_unknown_ad_sections(self):
        name = '电表'.encode('utf-8')
        section = bytes([len(name)+1, 9])+name
        result = self.bt.decode_advertisement(section+b'\x03\xEE\x01\x02'+section)
        self.assertEqual([v['value'] for v in result['names']], ['电表', '电表'])
        self.assertEqual(result['names'][0]['raw'], name)
        self.assertEqual(result['sections'][1]['data'], b'\x01\x02')
        self.assertEqual(result['raw'], section+b'\x03\xEE\x01\x02'+section)
        self.assertEqual(result['errors'], [])

    def test_write_parameters_and_slave_wire_types(self):
        self.bt.write_slaves(self.meter, [dict(mac=self.bt.SLAVE_AUTO_PAIR, asset=b'A'),
                                         dict(mac=self.bt.SLAVE_UNUSED, asset=b'B')])
        self.assertEqual(self.requests[-1]['value'], (1, [(2, [(9, b'\xFF'*6), (9, b'A')]),
            (2, [(9, self.bt.SLAVE_UNUSED), (9, b'B')])]))
        self.bt.write_parameters(self.meter, [dict(port=p.OAD_BLE_PORT, power=0,
                                                   advertising_ms=40, scanning_ms=100)])
        self.assertEqual(self.requests[-1]['value'], (1, [(2, [(81, int(p.OAD_BLE_PORT, 16)),
            (17, 0), (18, 40), (18, 100)])]))

    def test_bad_parameters_never_send(self):
        bt = self.bt
        invalid = [lambda: bt.set_enabled(self.meter, 1),
            lambda: bt.set_enabled(self.meter, True, minutes=0),
            lambda: bt.set_enabled(self.meter, True, index=2),
            lambda: bt.update_password(self.meter, '12345'),
            lambda: bt.write_locks(self.meter, [dict(mac='010203040506', asset=b'a')]),
            lambda: bt.write_parameters(self.meter, [dict(port=p.OAD_BLE_PORT, power=1,
                                                          advertising_ms=41, scanning_ms=100)]),
            lambda: bt.configure_calibration(self.meter, 7, bytes(6), [2402]),
            lambda: bt.configure_calibration(self.meter, 6, bytes(6), []),
            lambda: bt.configure_calibration(self.meter, 6, bytes(5), [2402]),
            lambda: bt.configure_calibration(self.meter, 6, bytes(6), [2401])]
        for operation in invalid:
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                operation()
        self.assertEqual(self.requests, [])

    def test_reads_preserve_dar_null_empty_and_frames(self):
        self.dar=20
        refused=self.bt.read_slaves(self.meter,quiet=True)
        self.assertEqual(refused['dar'],20)
        self.assertEqual(refused['response_choice'],'DAR')
        self.assertIsInstance(refused['raw'],p.ReadError)
        self.assertTrue(refused['tx_frames'][0].startswith(b'\xFE'*4+b'\x68'))
        self.assertTrue(refused['rx_frames'])
        self.dar=0
        self.value=(p.D_NULL,None)
        null=self.bt.read_modules(self.meter,quiet=True)
        self.assertEqual(null['raw'],self.value)
        self.assertIsNone(null['dar'])
        self.assertIsNone(null['decoded'])
        self.assertEqual(null['response_choice'],'Data')
        self.assertEqual(null['diagnostics'],[])
        self.value=(p.D_Array,[])
        self.assertEqual(self.bt.read_modules(self.meter,quiet=True)['decoded'],[])
        self.value=(1,[(2,[(17,1),(2,[(10,'meter'),(9,bytes.fromhex('C11CBE991DEF'))]),
                          (10,'123456'),(22,p.BLE_PAIR_JUST_WORKS),(9,bytes(20))])])
        valid=self.bt.read_modules(self.meter,quiet=True)
        self.assertEqual(valid['decoded'][0]['pairing_mode'],1)
        self.assertEqual(valid['diagnostics'],[])
        self.assertIsNone(valid['dar'])
        for field in ('ok','verified','accepted','read_success','standard_conformant','schema'):
            self.assertNotIn(field,valid)


    def test_nonstandard_module_keeps_raw_and_field_count_diagnostic(self):
        self.value=(p.D_Array,[(p.D_Struct,[(p.D_VisibleString,'BluetoothInfo'),
                                          (p.D_COMDCB,bytes([4,2,8,1,0]))])])
        result=self.bt.read_modules(self.meter,quiet=True)
        self.assertEqual(p.encode_data(*result['raw']),p.encode_data(*self.value))
        self.assertIsNone(result['decoded'])
        self.assertEqual(result['diagnostics'],[dict(kind='structure',path='$[0]',expected=dict(fields=5),actual=dict(fields=2))])


    def test_write_is_once_and_readback_is_explicit(self):
        devices=[dict(mac=self.bt.SLAVE_UNUSED,asset=b'asset')]
        self.apply_writes=True
        written=self.bt.write_slaves(self.meter,devices,quiet=True)
        self.assertEqual(written['dar'],0)
        self.assertEqual([v['operation'] for v in self.requests],['write'])
        read=self.bt.read_slaves(self.meter,quiet=True)
        self.assertEqual(read['decoded'],devices)
        self.assertEqual([v['operation'] for v in self.requests],['write','read'])
        self.dar=20
        before=len(self.requests)
        refused=self.bt.write_slaves(self.meter,devices,quiet=True)
        self.assertEqual(refused['dar'],20)
        self.assertEqual(len(self.requests),before+1)
        self.assertNotIn('readback',written)
        with self.assertRaises(TypeError):
            self.bt.write_slaves(self.meter,devices,verify=True)


    def test_restore_sends_only_selected_writes(self):
        snapshot=self.bt.snapshot_config(self.meter,quiet=True)
        self.requests.clear()
        rows=self.bt.restore_config(self.meter,snapshot,quiet=True)
        self.assertEqual(len(rows),3)
        self.assertTrue(all(row['response']['dar']==0 for row in rows))
        self.assertEqual([v['operation'] for v in self.requests],['write']*3)
        self.assertTrue(all('restored' not in row for row in rows))


    def test_rejected_action_is_once_and_timetag_explicit(self):
        self.dar = 20
        result = self.bt.set_enabled(self.meter, True, timetag=(STAMP, (1, 1)))
        self.assertEqual(result['response_choice'], 'DAR')
        self.assertEqual(result['dar'], 20)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0]['time_tag'], (STAMP, (1, 1)))

    def test_restore_skips_null_bad_schema_and_refusals(self):
        self.value = (0, None)
        snapshot = self.bt.snapshot_config(self.meter)
        self.assertEqual(len(self.requests), 3)
        self.assertIsNone(snapshot['enable_state'])
        self.bt.restore_config(self.meter, snapshot)
        self.assertEqual(len(self.requests), 3)
        self.value = (1, [])
        snapshot = self.bt.snapshot_config(self.meter)
        snapshot['entries'][p.OAD_BLE_PARAMETERS]['raw'] = (0, None)
        self.dar = 20
        rows = self.bt.restore_config(self.meter, snapshot)
        self.assertEqual(len(self.requests), 8)
        self.assertEqual([row['response']['dar'] for row in rows if row['response'] is not None],[20,20])
        self.assertEqual(rows[0]['response']['dar'], 20)
        self.assertIn('skip_reason', rows[1])

    def test_mac_example_bounds_and_no_inferred_address_type(self):
        self.assertEqual(self.bt.mac_from_meter_address('123456789999'), 'C1:1C:BE:99:1D:EF')
        parsed = self.bt.decode_mac('C1:1C:BE:99:1D:EF')
        self.assertEqual(parsed['meter_address'], '123456789999')
        self.assertEqual(parsed['device_type'], self.bt.DEVICE_METER)
        self.assertIsNone(parsed['address_type'])
        self.assertFalse(self.bt.decode_mac('FFFFFFFFFFFF')['static_bits_valid'])
        for address in ('ABC', '１２３', '1000000000000', -1, True):
            with self.subTest(address=address), self.assertRaises(ValueError):
                self.bt.mac_from_meter_address(address)

    def test_advertisement_byte_order_pin_and_scan_response(self):
        from uuid import UUID
        from meterlib import ble
        for pin, mode in ((b'\xFF'*16, 'disabled'), (b'123456'+b'\xFF'*10, 'plaintext_fallback'),
                          (bytes(range(16)), 'ciphertext_unspecified')):
            parsed = self.bt.decode_advertisement(bytes.fromhex('02010616FF01010212E2') + pin)
            self.assertFalse(parsed['errors'])
            self.assertEqual(parsed['manufacturers'][0]['feature_code'], 0xE212)
            self.assertEqual(parsed['manufacturers'][0]['pin_mode'], mode)
        scan = bytes([17, 7]) + UUID(ble.SERVICE_UUID).bytes[::-1] + bytes.fromhex('09FF0102C11CBE991DEF')
        parsed = self.bt.decode_advertisement(scan, scan_response=True)
        self.assertEqual(parsed['service_uuids'], [ble.SERVICE_UUID])
        self.assertEqual(parsed['manufacturers'][0]['mac_bytes'], bytes.fromhex('C11CBE991DEF'))
        self.assertFalse(parsed['errors'])
        self.assertTrue(self.bt.decode_advertisement(scan)['errors'])
        self.assertTrue(self.bt.decode_advertisement(bytes.fromhex('16FF0102'))['errors'])

    def test_scan_keeps_each_event_and_os_reconstruction_source(self):
        from types import SimpleNamespace as N
        from meterlib import ble
        data = bytes.fromhex('01010212E2') + b'\xFF'*16
        def event(stamp, scan=False):
            advertisement = N(data_sections=[], manufacturer_data=[N(company_id=int.from_bytes(data[:2], 'little'),
                data=data[2:])], service_uuids=[], local_name='', flags=6)
            return N(advertisement=advertisement, timestamp=stamp, bluetooth_address_type=1,
                     advertisement_type=4 if scan else 0, raw_signal_strength_in_dbm=-60)
        pair = N(adv=event(1), scan=None)
        device = N(address='C1:1C:BE:99:1D:EF', name='meter')
        advertisement = N(platform_data=(None, pair), local_name=None, rssi=-60,
                          manufacturer_data={}, service_data={}, service_uuids=[])
        rows = {}
        ble._scan_row(rows, device, advertisement)
        ble._scan_row(rows, device, advertisement)  # 同一事件被聚合重报时去重。
        pair.adv = event(2)
        ble._scan_row(rows, device, advertisement)
        row = rows[device.address]
        self.assertEqual(len(row['callbacks']), 3)
        self.assertEqual(len(row['observations']), 2)
        self.assertIsNone(row['observations'][0]['raw_ad'])
        self.assertIn('重组', row['observations'][0]['sections'][0]['source'])
        parsed = self.bt.decode_advertisement(row['observations'][0]['ad_bytes'])
        self.assertEqual(parsed['manufacturers'][0]['company_bytes'], b'\x01\x02')
        advertisement.platform_data = ()
        ble._scan_row(rows, device, advertisement)
        self.assertIn('raw_unavailable_reason', row)

    def test_mock_gatt_full_698_frame_chunking_pairing_and_cleanup(self):
        import time
        from types import SimpleNamespace as N
        from meterlib import ble
        write = N(uuid=ble.WRITE_UUID, handle=1, properties=['write-without-response'],
                  max_write_without_response_size=20, descriptors=[])
        notify = N(uuid=ble.NOTIFY_UUID, handle=2, properties=['notify'],
                   max_write_without_response_size=20,
                   descriptors=[N(uuid='00002902-0000-1000-8000-00805f9b34fb', handle=3)])
        service = N(uuid=ble.SERVICE_UUID, handle=0, characteristics=[write, notify])
        class Services(list):
            def get_service(self, uuid):
                return service
        class Client:
            mtu_size = 247
            def __init__(self, device, **options):
                self.services = Services([service])
                self.is_connected = False
                self.buffer, self.chunks = bytearray(), []
                self.disconnect_callback = options['disconnected_callback']
                self.pairing = N(is_paired=False, can_pair=True, protection_level=0)
            async def connect(self):
                self.is_connected = True
            async def start_notify(self, characteristic, callback):
                self.callback = callback
            async def write_gatt_char(self, characteristic, chunk, response):
                if getattr(self, 'stall_write', False):
                    await __import__('asyncio').Event().wait()
                self.chunks.append(bytes(chunk))
                self.buffer.extend(chunk)
                frame = p.extract_frame(self.buffer)
                if frame:
                    decoded = p.decode_frame(frame)
                    req = p.decode_request(decoded['apdu'])
                    raw = response_frame(normal(req['oad'], (p.D_Array, []), req['piid']), decoded['address'])
                    for offset in range(0, len(raw), 7):
                        self.callback(notify, raw[offset:offset + 7])
            async def pair(self):
                self.pairing.is_paired = True
            async def unpair(self):
                self.pairing.is_paired = False
                self.is_connected = False
                self.disconnect_callback(self)
            async def disconnect(self):
                self.is_connected = False
                self.disconnect_callback(self)
        async def pair_fixture(*args):
            return dict(paired=True)
        async def public_state(link):
            return dict(paired=link._client.pairing.is_paired, address_type=dict(value=1, name='RANDOM'))
        with patch.object(ble, '_bleak', return_value=(Client, None)), patch.object(ble.BleLink, '_state', public_state), patch.object(ble,'_windows_pair',new=pair_fixture):
            link = ble.open_link(N(address='C1:1C:BE:99:1D:EF'),pair_policy=ble.PAIR_NONE)
            try:
                meter = Meter.attach(link)
                self.assertEqual(self.bt.read_modules(meter, quiet=True)['decoded'],[])
                self.assertTrue(all(len(chunk) <= 20 for chunk in link._client.chunks))
                self.assertTrue(link.pair()['paired'])
                self.assertFalse(link.unpair()['paired'])
                self.assertIsNone(link.state()['encrypted'])
                self.assertFalse(link.state()['connected'])
                self.assertIsNone(link.state()['mtu'])
                link._notify(notify, b'last')
                link._submit(link._client.disconnect())
                self.assertEqual(link.read(4), b'last')
                with self.assertRaises(ConnectionError):
                    link.read(1)
                old_callback = link._client.callback
                meter.buffer.extend(b'stale frame')
                meter.pending.append(dict(stale=True))
                meter._segments['old'] = dict(parts=[b'old'])
                link._notify(notify, b'stale tail')
                link.reconnect()
                self.assertTrue(link.is_connected)
                self.assertEqual(meter.buffer, b'')
                self.assertEqual(meter.pending, [])
                self.assertEqual(meter._segments, {})
                self.assertEqual(link.in_waiting, 0)
                old_callback(notify, b'old connection')
                self.assertEqual(link.in_waiting, 0)
                self.assertIn('stale_notify_ignored', [r['event'] for r in link.records()])
                link._client.stall_write = True
                link.write_timeout = .02
                started = time.monotonic()
                with self.assertRaises(TimeoutError):
                    link.write_with_timeout(b'stalled', 1.0)
                self.assertLess(time.monotonic() - started, .5)
                with self.assertRaises(ConnectionError):
                    link.write(b'cannot reuse partial request')
                link.reconnect()
                self.assertEqual(self.bt.read_modules(meter, quiet=True)['decoded'],[])
            finally:
                link.close()
            self.assertFalse(link._thread.is_alive())
            self.assertTrue(link._loop.is_closed())
            self.assertIn('notify_subscription_completed', [r['event'] for r in link.records()])
            disconnected = [r for r in link.records() if r['event'] == 'disconnected']
            self.assertTrue(any(r['local_request'] == 'unpair' and r['initiator'] == 'local' for r in disconnected))
            self.assertTrue(any(r['local_request'] is None and r['initiator'] is None for r in disconnected))
            self.assertEqual(disconnected[-1]['local_request'], 'close')
            self.assertTrue(all('stage' in r and r['elapsed'] >= 0 for r in link.records()))

    def test_windows_pin_ceremony_success_already_paired_failure_and_timeout(self):
        import asyncio
        from types import SimpleNamespace as N
        from unittest.mock import AsyncMock, Mock
        from meterlib import ble
        from winrt.windows.devices.enumeration import (
            DevicePairingKinds as K, DevicePairingResultStatus as S, DevicePairingProtectionLevel as P)
        for mode in ('success', 'already', 'failed', 'timeout'):
            with self.subTest(mode=mode):
                records, calls = [], []
                args = N(pairing_kind=K.PROVIDE_PIN, accept_with_pin=Mock())
                custom = Mock()
                def register(handler):
                    custom.handler = handler
                    return 7
                custom.add_pairing_requested.side_effect = register
                async def pair(kinds, protection):
                    calls.append((kinds, protection))
                    custom.handler(None, args)
                    if mode == 'timeout':
                        await asyncio.Event().wait()
                    return N(status=S.FAILED if mode == 'failed' else S.PAIRED,
                             protection_level_used=P.ENCRYPTION_AND_AUTHENTICATION)
                custom.pair_with_protection_level_async.side_effect = pair
                requester = N(device_information=N(pairing=N(custom=custom)), close=Mock())
                states = [dict(paired=mode == 'already'), dict(paired=True)]
                async def run():
                    return await asyncio.wait_for(ble._windows_pair('C1:1C:BE:99:1D:EF', '654321',
                        lambda event, **fields: records.append(dict(event=event, **fields)),
                        pairing_mode=p.BLE_PAIR_PASSKEY_ENTRY), .05)
                with patch.object(ble, '_windows_device', AsyncMock(return_value=requester)), \
                     patch.object(ble, '_pairing_state', AsyncMock(side_effect=states)):
                    if mode == 'failed':
                        with self.assertRaisesRegex(ConnectionError, 'FAILED'):
                            asyncio.run(run())
                    elif mode == 'timeout':
                        with self.assertRaises(TimeoutError):
                            asyncio.run(run())
                    else:
                        self.assertTrue(asyncio.run(run())['paired'])
                requester.close.assert_called_once()
                if mode == 'already':
                    custom.add_pairing_requested.assert_not_called()
                else:
                    args.accept_with_pin.assert_called_once_with('654321')
                    custom.remove_pairing_requested.assert_called_once_with(7)
                    self.assertEqual(calls, [(K.PROVIDE_PIN, P.ENCRYPTION_AND_AUTHENTICATION)])
                self.assertNotIn('654321', str(records))

    def test_connection_failure_preserves_pair_evidence_and_stops_before_gatt(self):
        from types import SimpleNamespace as N
        from unittest.mock import Mock
        from meterlib import ble
        client = Mock()
        async def failed(device, pin, record, policy, pairing_mode):
            record('pair_result', status=dict(value=19, name='FAILED'))
            raise ConnectionError('failed with 654321')
        with patch.object(ble, '_bleak', return_value=(client, None)), \
             patch.object(ble, '_windows_pair', failed):
            with self.assertRaises(ble.BleConnectionError) as error:
                ble.open_link(N(address='C1:1C:BE:99:1D:EF'), pin='654321', pairing_mode=p.BLE_PAIR_PASSKEY_ENTRY, pair_timeout=.1)
        client.assert_not_called()
        self.assertEqual(error.exception.ble_stage, '配对')
        self.assertIn('pair_result', [r['event'] for r in error.exception.ble_records])
        self.assertNotIn('654321', str(error.exception) + str(error.exception.ble_records))
        with patch.object(ble, '_bleak', return_value=(client, None)):
            for pin in ('１２３４５６', '12345', 123456):
                with self.assertRaises(ValueError):
                    ble.open_link(N(address='C1:1C:BE:99:1D:EF'),pin=pin,pairing_mode=p.BLE_PAIR_PASSKEY_ENTRY)

    def test_pin_pairing_precedes_connect_and_has_own_timeout_budget(self):
        import asyncio
        from types import SimpleNamespace as N
        from meterlib import ble
        calls = []
        class Client:
            is_connected = False
            mtu_size = 23
            def __init__(self, device, **options):
                calls.append('client')
                self.assert_pair = options['pair']
            async def connect(self):
                calls.append('connect')
                self.is_connected = True
                raise RuntimeError('service discovery failed')
            async def disconnect(self):
                self.is_connected = False
        async def paired(device, pin, record, policy, pairing_mode):
            calls.append('pair')
            await asyncio.sleep(.03)  # 配对时间超过连接超时，仍须等到配对完成。
            return dict(paired=True)
        with patch.object(ble, '_bleak', return_value=(Client, None)), patch.object(ble, '_windows_pair', paired):
            with self.assertRaises(ble.BleConnectionError) as error:
                ble.open_link(N(address='C1:1C:BE:99:1D:EF'), pin='654321', pairing_mode=p.BLE_PAIR_PASSKEY_ENTRY, pair_timeout=.2, connect_timeout=.01)
        self.assertEqual(calls, ['pair', 'client', 'connect'])
        self.assertEqual(error.exception.ble_stage, '连接及服务发现')
        self.assertIn('pair_completed', [r['event'] for r in error.exception.ble_records])

    def test_just_works_and_existing_policy_never_remove_bond(self):
        import asyncio
        from types import SimpleNamespace as N
        from unittest.mock import AsyncMock,Mock
        from meterlib import ble
        from winrt.windows.devices.enumeration import DevicePairingKinds as K,DevicePairingResultStatus as S,DevicePairingProtectionLevel as P
        args=N(pairing_kind=K.CONFIRM_ONLY,accept=Mock(),accept_with_pin=Mock())
        custom=Mock()
        def register(handler):
            custom.handler=handler
            return 1
        custom.add_pairing_requested.side_effect=register
        async def pair(kinds,protection):
            self.assertEqual(kinds,K.CONFIRM_ONLY)
            self.assertEqual(protection,P.ENCRYPTION)
            custom.handler(None,args)
            return N(status=S.PAIRED,protection_level_used=P.ENCRYPTION)
        custom.pair_with_protection_level_async=AsyncMock(side_effect=pair)
        pairing=N(custom=custom,unpair_async=AsyncMock())
        requester=N(device_information=N(pairing=pairing),close=Mock())
        with patch.object(ble,'_windows_device',AsyncMock(return_value=requester)),patch.object(ble,'_pairing_state',AsyncMock(side_effect=[dict(paired=False),dict(paired=True)])):
            asyncio.run(ble._windows_pair('target',None,lambda *a,**kw:None))
        args.accept.assert_called_once_with()
        args.accept_with_pin.assert_not_called()
        pairing.unpair_async.assert_not_awaited()
        custom.remove_pairing_requested.assert_called_once_with(1)
        custom.reset_mock()
        with patch.object(ble,'_windows_device',AsyncMock(return_value=requester)),patch.object(ble,'_pairing_state',AsyncMock(return_value=dict(paired=False))):
            with self.assertRaisesRegex(ConnectionError,'要求已有配对'):
                asyncio.run(ble._windows_pair('target',None,lambda *a,**kw:None,ble.PAIR_REQUIRE_EXISTING))
        custom.add_pairing_requested.assert_not_called()
        pairing.unpair_async.assert_not_awaited()


    def test_formal_script_keeps_null_empty_unexpected_data_and_restore_evidence(self):
        import contextlib
        import io
        import runpy
        from types import SimpleNamespace as N
        from unittest.mock import Mock
        script = runpy.run_path(str(ROOT / 'project/tests_com/_test_7_1_bluetooth.py'), run_name='_offline_script')
        meter = Mock()
        values = [(p.D_NULL, None), (p.D_Array, []), (p.D_Array, [(p.D_Long64Un, 1)]),
                  (p.D_Array, [(p.D_DoubleLong, 0)]), (p.D_NULL, None)]
        def exchange(request, **options):
            index = meter.exchange.call_count - 1
            return dict(values={p.decode_request(request)['oad']: values[index]})
        meter.exchange.side_effect = exchange
        evidence = dict(reads=[])
        with contextlib.redirect_stdout(io.StringIO()):
            script['collect_reads'](meter, N(is_connected=False), evidence, '首次连接', 1, 1)
        self.assertEqual([row['response'] for row in evidence['reads']], values)
        self.assertTrue(all('error' not in row and 'ok' not in row and 'status' not in row
                            for row in evidence['reads']))
        meter.exchange.side_effect = ConnectionError('disconnected')
        with contextlib.redirect_stdout(io.StringIO()):
            script['collect_reads'](meter, N(is_connected=False), evidence, '重新连接', 2, 1)
        self.assertEqual(len(evidence['reads']), 15)
        self.assertTrue(all(row['error_type'] == 'ConnectionError' for row in evidence['reads'][5:]))
        evidence = {}
        self.apply_writes = True
        script['apply_configuration'](self.meter, evidence, dict(slaves=[dict(mac=self.bt.SLAVE_UNUSED, asset=b'a')]), 1)
        self.assertEqual(evidence['config_writes'][0]['dar'],0)
        self.assertEqual(evidence['config_readbacks'][0]['response_choice'],'Data')
        restored = self.bt.restore_config(self.meter, evidence['config_snapshot'])
        self.assertTrue(all(row['response']['dar']==0 for row in restored))
        self.dar = 6
        self.requests.clear()
        with self.assertRaisesRegex(RuntimeError, '停止配置修改'):
            script['apply_configuration'](self.meter, {}, dict(slaves=[]), 1)
        self.assertTrue(all(row['operation'] == 'read' for row in self.requests))

    def test_formal_script_records_clock_raw_data_and_report_without_verdicts(self):
        import contextlib
        import io
        import runpy
        import tempfile
        from unittest.mock import Mock
        script = runpy.run_path(str(ROOT / 'project/tests_com/_test_7_1_bluetooth.py'), run_name='_offline_script')
        evidence = dict(reads=[], transport=[], clock_reads=[])
        meter = Mock()
        meter.exchange.return_value = dict(values={p.OAD_CLOCK: (p.D_NULL, None)})
        with contextlib.redirect_stdout(io.StringIO()):
            script['record_clock'](meter, evidence, '首次连接', 1)
        self.assertEqual(evidence['clock_reads'][0]['response'], (p.D_NULL, None))
        self.assertNotIn('error', evidence['clock_reads'][0])
        meter.exchange.side_effect = TimeoutError('clock timeout')
        clock = script['collect_clock'](meter, '重新连接', 1)
        self.assertEqual(clock['error_type'], 'TimeoutError')
        self.assertNotIn('ok', clock)
        self.assertNotIn('status', clock)
        data = dict(password='654321', pin='654321', raw=b'654321', frame='FE36353433323116')
        redacted = script['evidence_json'](data, '654321')
        self.assertNotIn('654321', redacted)
        self.assertNotIn('363534333231', redacted)
        self.assertIn('PIN已隐藏', redacted)
        evidence['secrets'] = data
        with tempfile.TemporaryDirectory() as folder:
            stem = Path(folder) / 'bluetooth'
            script['save_report'](evidence, stem, '654321')
            saved = json.loads(stem.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['secrets']['password'], '[PIN已隐藏]')
            self.assertEqual(saved['clock_reads'][0]['response'], [p.D_NULL, None])
            self.assertNotIn('results', saved)
            self.assertNotIn('items', saved)
            page = stem.with_suffix('.html').read_text(encoding='utf-8')
            self.assertIn('完整收发记录', page)
            self.assertNotIn('654321', page)
            for word in ('结论', '通过', '失败', '未验证'):
                self.assertNotIn(word, page)

    def test_script_reports_actual_assigned_request_piid_on_success_and_timeout(self):
        import runpy
        script = runpy.run_path(str(ROOT / 'project/tests_com/_test_7_1_bluetooth.py'), run_name='_offline_script')
        for received in (True, False):
            meter = session(lambda serial, frame: [response_frame(normal(p.OAD_CLOCK,
                (p.D_NULL, None), p.decode_request(frame['apdu'])['piid']), frame['address'])] if received else [])
            row = {}
            if received:
                script['read_value'](meter, p.OAD_CLOCK, 0.03, row)
            else:
                with self.assertRaises(p.CommunicationError):
                    script['read_value'](meter, p.OAD_CLOCK, 0.03, row)
            self.assertEqual(row['request_apdu'], meter.ser.tx[0]['apdu'])
            self.assertNotEqual(row['request_apdu'][2], 0)

    def test_transport_schema_range_and_selected_restore_are_independent(self):
        from unittest.mock import Mock
        meter=Mock()
        meter.exchange.side_effect=TimeoutError('offline timeout')
        result=self.bt.read_modules(meter)
        self.assertIsNone(result['dar'])
        self.assertEqual(result['error']['type'],'TimeoutError')
        self.assertIsNone(result['response_choice'])
        meter.exchange.side_effect=None
        meter.exchange.return_value=dict(service_code=p.C_ErrorResponse,dar=20)
        self.assertEqual(self.bt.read_modules(meter)['response_choice'],'DAR')
        self.value=(1,[(2,[(81,int(p.OAD_BLE_PORT,16)),(17,9),(18,41),(18,1)])])
        result=self.bt.read_parameters(self.meter,quiet=True)
        self.assertEqual(result['decoded'][0]['power'],9)
        self.assertEqual(result['decoded'][0]['advertising_ms'],41)
        self.assertEqual(len(result['diagnostics']),3)
        self.value=(1,[])
        saved=self.bt.snapshot_config(self.meter,quiet=True)
        self.requests.clear()
        rows=self.bt.restore_config(self.meter,dict(entries={p.OAD_BLE_SLAVES:saved['entries'][p.OAD_BLE_SLAVES]}),quiet=True)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['response']['dar'],0)
        self.assertEqual([v['oad'] for v in self.requests],[p.OAD_BLE_SLAVES])


    def test_complete_ad_name_unknown_bytes_and_truncation_are_preserved(self):
        result = self.bt.decode_advertisement(bytes.fromhex('0409454C4D03EE0102'))
        self.assertEqual(result['names'][0]['raw'], b'ELM')
        self.assertEqual(result['complete_name'], 'ELM')
        self.assertFalse(result['errors'])
        self.assertEqual(result['sections'][-1]['data'], b'\x01\x02')
        bad = self.bt.decode_advertisement(bytes.fromhex('09FF0102'))
        self.assertTrue(bad['errors'])
        self.assertEqual(bad['unparsed'], bytes.fromhex('09FF0102'))

    def test_script_records_rejected_switch_commands_and_exits_calibration(self):
        import runpy
        from types import SimpleNamespace as N
        from meterlib import ble
        script = runpy.run_path(str(ROOT / 'project/tests_com/_test_7_1_bluetooth.py'), run_name='_offline_script')
        args = N(finish_enable_minutes=255, timeout=1, scan_time=1)
        evidence = dict(errors=[], transport=[])
        target = dict(address='C1:00:00:00:00:01', device=object())
        with patch.object(self.bt, 'set_enabled', side_effect=[dict(dar=None), dict(dar=6), dict(dar=0)]) as send, \
             patch.object(ble, 'scan', return_value=[]), \
             patch.object(ble, 'open_link', side_effect=ConnectionError('no connection')):
            self.assertIsNone(script['switch_cycle'](self.meter, target, {}, args, evidence))
            self.assertEqual([call.args[1] for call in send.call_args_list], [False, True, True])
        self.assertEqual(len(evidence['switch']['observations']), 2)
        self.assertEqual([row['result']['dar'] for row in evidence['switch']['commands']], [None, 6])
        with patch.object(self.bt, 'configure_calibration') as configure:
            with self.assertRaises(ValueError):
                script['calibration_request'](self.meter, dict(pulse=6, meter_address='00', channels=[2402]), 1, {})
            configure.assert_not_called()
        plan = dict(pulse=6, meter_address='123456789999', channels=[2402])
        data = {}
        with patch.object(self.bt, 'configure_calibration', side_effect=[dict(dar=None), dict(dar=0)]) as configure:
            self.assertIsNone(script['calibration_request'](self.meter, plan, 1, data))
            self.assertEqual([call.args[1] for call in configure.call_args_list], [6, p.BLE_PULSE_EXIT])
        self.assertIsNone(data['calibration']['command']['dar'])
        self.assertEqual(data['calibration']['exit']['dar'], 0)

    def test_script_switch_preserves_finish_dar_and_clock_data_without_verdict(self):
        import runpy
        from types import SimpleNamespace as N
        from meterlib import ble
        script = runpy.run_path(str(ROOT / 'project/tests_com/_test_7_1_bluetooth.py'), run_name='_offline_script')
        target = dict(address='C1:00:00:00:00:01', device=object())
        args = N(finish_enable_minutes=255, timeout=1, scan_time=1)
        evidence = dict(errors=[], transport=[])
        link = N(records=lambda:[], close=lambda: None)
        with patch.object(self.bt, 'set_enabled', side_effect=[dict(dar=0), dict(dar=0), dict(dar=6)]), \
             patch.object(ble, 'scan', side_effect=[[], [target]]), \
             patch.object(ble, 'open_link', return_value=link), \
             patch.object(Meter, 'attach', return_value=self.meter):
            self.assertIsNone(script['switch_cycle'](self.meter, target, {}, args, evidence))
        self.assertEqual(evidence['switch']['finish']['dar'], 6)
        self.assertIn('clock_read', evidence['switch']['observations'][1])
        self.assertNotIn('status', evidence['switch'])

    def test_formal_main_keeps_running_after_clock_timeout_and_reports_each_phase(self):
        import contextlib
        import io
        import runpy
        import tempfile
        from meterlib import ble
        from common import runlog
        script = runpy.run_path(str(ROOT / 'project/tests_com/_test_7_1_bluetooth.py'), run_name='_offline_script')
        g = script['main'].__globals__
        links, exchanges, saved = [], [], []
        class Link:
            def __init__(self):
                self.is_connected, self._records = True, []
                self.index = len(links)
                self.health_attempted = False
                links.append(self)
            def records(self):
                return list(self._records)
            def services(self):
                return []
            def state(self):
                return dict(encrypted=None)
            def close(self):
                self.is_connected = False
                self._records.append(dict(event='disconnected', initiator='local', local_request='close'))
            def exchange(self, request, **options):
                oad = p.decode_request(request)['oad']
                exchanges.append((self.index, oad))
                if oad == p.OAD_CLOCK:
                    if self.index in (0, 2) and not self.health_attempted:
                        self.health_attempted = True
                        raise TimeoutError('first health check')
                    value = (p.D_DateTimeS, STAMP)
                elif oad == p.OAD_CURRENT:
                    value = (p.D_Array, [(p.D_DoubleLong, 0)])
                elif oad == p.compose_oad(0x2000, 2):
                    value = (p.D_Array, [(p.D_LongUnsigned, 2300)])
                elif oad == p.OAD_ENERGY_FORWARD_TOTAL_2:
                    value = (p.D_Array, [(p.D_DoubleLongUn, 1)])
                elif oad == p.OAD_ENERGY_FORWARD_TOTAL_4:
                    value = (p.D_Array, [(p.D_Long64Un, 100)])
                else:
                    value = (p.D_NULL, None)
                return dict(values={oad: value})
        target = dict(address='C1:00:00:00:00:01', device=object(), service_uuids=[ble.SERVICE_UUID], observations=[])
        with tempfile.TemporaryDirectory() as folder:
            def save(evidence, stem, pin=None):
                saved.append(evidence)
                script['save_report'](evidence, Path(folder) / 'offline', pin)
            with patch.object(ble, 'scan', return_value=[target]), \
                 patch.object(ble, 'open_link', side_effect=lambda *args, **kwargs: Link()), \
                 patch.object(Meter, 'attach', side_effect=lambda link: link), \
                 patch.object(runlog, 'run', return_value=contextlib.nullcontext()), \
                 patch.dict(g, save_report=save), \
                 patch.object(sys, 'argv', ['7-1', '--rounds', '1', '--idle-seconds', '0.01']), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(script['main'](), 0)
            self.assertEqual(len(links), 3)
            self.assertTrue(all(not link.is_connected for link in links))
            evidence = saved[0]
            self.assertEqual(len(evidence['reads']), 10)
            self.assertEqual(len(evidence['configuration_reads']), 10)
            self.assertEqual({r['phase'] for r in evidence['configuration_reads']}, {'首次连接', '重新连接'})
            self.assertEqual(evidence['clock_reads'][0]['error_type'], 'TimeoutError')
            self.assertEqual(evidence['clock_reads'][1]['response'], (p.D_DateTimeS, STAMP))
            self.assertTrue(any(index == 0 and oad == p.OAD_CURRENT for index, oad in exchanges))
            stages = {r['name']: r for r in evidence['stages']}
            self.assertTrue(stages['首次连接']['completed'])
            self.assertTrue(stages['重新连接']['completed'])
            self.assertTrue(stages['空闲观察前']['executed'])
            self.assertTrue(stages['空闲观察前']['completed'])
            self.assertEqual(evidence['clock_reads'][2]['error_type'], 'TimeoutError')
            self.assertTrue(evidence['idle']['started_connected'])
            self.assertFalse(evidence['idle']['disconnected'])
            self.assertGreaterEqual(evidence['idle']['observed_seconds'], 0.01)
            self.assertNotIn('valid_communication', evidence['idle'])
            self.assertNotIn('results', evidence)
            self.assertNotIn('items', evidence)
            self.assertTrue(all('status' not in row for row in evidence['stages']))
            self.assertFalse(stages['蓝牙启停']['executed'])
            page = (Path(folder) / 'offline.html').read_text(encoding='utf-8')
            self.assertIn('阶段执行记录', page)
            self.assertIn('first health check', page)
            self.assertIn('null', page)

    def test_formal_script_addresses_and_broadcast_preserve_actual_fields(self):
        import runpy
        from uuid import UUID
        from meterlib import ble
        script = runpy.run_path(str(ROOT / 'project/tests_com/_test_7_1_bluetooth.py'), run_name='_offline_script')
        row = dict(address='C1:1C:BE:99:1D:EE', observations=[dict(address_type=dict(value=1, name='Random'))])
        self.value = (9, bytes.fromhex('123456789999'))
        result = script['collect_addresses'](row, self.meter, 1)
        self.assertEqual(result['scan_address'], row['address'])
        self.assertEqual(result['response'], self.value)
        self.assertNotIn('status', result)
        self.assertNotIn('expected_mac', result)
        row['observations'] = []
        self.value = (0, None)
        result = script['collect_addresses'](row, self.meter, 1)
        self.assertEqual(result['response'], (0, None))
        self.assertEqual(result['address_types'], [])
        adv = bytes.fromhex('0201060408454C4D16FFC0010212E2') + b'\xFF'*16
        scan = bytes([17, 7]) + UUID(ble.SERVICE_UUID).bytes[::-1] + bytes.fromhex('09FF0102C11CBE991DEF')
        observations = [dict(ad_bytes=raw, raw_ad=raw, scan_response=is_scan, flags=None,
            os_timestamp=str(number), address_type=None, sections=[dict(source='WinRT data_sections')])
            for number, (raw, is_scan) in enumerate(((adv, False), (scan, True)))]
        row['observations'] = observations
        result = script['collect_advertisements'](row)
        self.assertEqual(result['observations'][0]['manufacturers'][0]['device_type'], 192)
        self.assertNotIn('status', result)
        self.assertNotIn('checks', result)
        observations[1]['raw_ad'] = None
        self.assertFalse(script['collect_advertisements'](row)['observations'][1]['raw_ad_available'])
        observations[0]['ad_bytes'] = bytes.fromhex('16FF0102')
        self.assertTrue(script['collect_advertisements'](row)['observations'][0]['errors'])


if __name__ == '__main__':
    logdir=ROOT/'project/tests_com/log'
    logdir.mkdir(exist_ok=True,parents=True)
    path=logdir/f'698_protocol_{datetime.now():%Y%m%d_%H%M%S}.log'
    with path.open('w',encoding='utf-8') as log, contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        result=unittest.TextTestRunner(stream=log,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
    print(path.read_text(encoding='utf-8'))
    print('日志：',path)
    raise SystemExit(0 if result.wasSuccessful() else 1)
