import re

def gdb_ints(text):
    if not text or 'optimized out' in text or 'No symbol' in text:
        return []
    body = re.sub("'(\\\\.|[^'])*'", '', str(text))
    body = re.sub(r'(-?0x[0-9a-fA-F]+|-?\d+)\s*<repeats\s+(\d+)\s+times>', lambda m: ', '.join([m.group(1)] * int(m.group(2))), body)
    out = []
    for tok in re.findall('-?0x[0-9a-fA-F]+|-?\\d+', body):
        out.append(int(tok, 16) if '0x' in tok.lower() else int(tok))
    return out


def gb1(text):
    """Parse one scalar value printed by GDB.

    A missing or compound value returns ``None`` so callers can distinguish
    an unreadable byte from a real zero.
    """
    values = gdb_ints(text)
    return values[0] if len(values) == 1 else None


def gdb_sym(text):
    """Parse a GDB enum or symbol name, preserving unreadable values."""
    if not text or 'optimized out' in text or 'No symbol' in text:
        return None
    match = re.search(r'[A-Za-z_]\w*', str(text).strip())
    return match.group(0) if match else str(text).strip()

_GDB_ESC = {'a': 7, 'b': 8, 'f': 12, 'n': 10, 'r': 13, 't': 9, 'v': 11, '\\': 92, "'": 39, '"': 34, '?': 63}

_REP_QUOTED = re.compile('(\'(?:[^\'\\\\]|\\\\.)*\'|\\"(?:[^\\"\\\\]|\\\\.)*\\")\\s*<repeats\\s+(\\d+)\\s+times>')

def _gdb_lit_bytes(seg):
    out = []
    i, n = (0, len(seg))
    while i < n:
        c = seg[i]
        if c != '\\':
            out.append(ord(c) & 255)
            i += 1
            continue
        i += 1
        if i >= n:
            break
        c = seg[i]
        if c in '01234567':
            j, k = (i, i)
            while k < n and k < i + 3 and (seg[k] in '01234567'):
                k += 1
            out.append(int(seg[j:k], 8) & 255)
            i = k
        elif c == 'x':
            j, k = (i + 1, i + 1)
            while k < n and k < i + 3 and (seg[k] in '0123456789abcdefABCDEF'):
                k += 1
            out.append(int(seg[j:k], 16) & 255 if k > j else ord('x'))
            i = k
        else:
            out.append(_GDB_ESC.get(c, ord(c)) & 255)
            i += 1
    return out

def gdb_bytes(text):
    s = str(text or '')
    if 'optimized out' in s or 'No symbol' in s:
        return []
    s = s.strip()
    if not s:
        return []
    s = _REP_QUOTED.sub(_expand_quoted_repeats, s)
    out = []
    if s.startswith('"'):
        for _m in re.finditer('"((?:[^"\\\\]|\\\\.)*)"|\\\'((?:[^\\\'\\\\]|\\\\.)*)\\\'', s):
            out.extend(_gdb_lit_bytes(_m.group(1) if _m.group(1) is not None else _m.group(2)))
        return out
    if '{' in s and '}' in s:
        body = s[s.index('{') + 1:s.rindex('}')]

        def _expand(m):
            _v = gdb_ints(m.group(1))
            return ', '.join([str(_v[-1] & 255) if _v else '0'] * int(m.group(2)))
        body = re.sub('([^,{}]*?)\\s*<repeats\\s+(\\d+)\\s+times>', _expand, body)
        if '"' in body or "'" in body:
            body = re.sub('"((?:[^"\\\\]|\\\\.)*)"', lambda m: ', '.join((str(v) for v in _gdb_lit_bytes(m.group(1)))), body)
            body = re.sub("'((?:[^'\\\\]|\\\\.)*)'", lambda m: ', '.join((str(v) for v in _gdb_lit_bytes(m.group(1)))), body)
        out.extend((v & 255 for v in gdb_ints(body)))
        return out
    return []

def _expand_quoted_repeats(m):
    unit, n = (m.group(1), int(m.group(2)))
    return ', '.join([unit] * n)
