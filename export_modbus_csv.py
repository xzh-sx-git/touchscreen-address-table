#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Modbus RTU CSV 更新工具 v8
==========================
根据工程目录下的 DataDefine.h，在已有模板CSV基础上补充缺失条目、修正错误条目。
仅处理三个用户分区: GUR(Read.User) / GUW(Write.User) / GUS(Save.User)

用法:
    python export_modbus_csv.py <工程目录> -i <模板CSV> [-o <输出CSV>]

    python export_modbus_csv.py . -i ModbusRTU_地址从0开始_串口.csv
    python export_modbus_csv.py . -i 模板.csv -o 新表.csv

选项:
    -i, --input      模板CSV文件路径（必填）
    -o, --output     输出CSV文件路径（默认: 模板文件同目录_updated.csv）
    --auto-calc      冲突时自动使用计算值，跳过交互
    --encoding, -e   输出编码（默认 gb18030）
    --help, -h       显示帮助

地址计算规则:
    寄存器地址 = 分区基址 + 字节偏移 / 2
    类型映射: float→DF  u32/s32/int→DUB  u16/u8→WUB  位域→INTEGER
"""

import re, os, sys, csv, io, argparse

# ============================================================
# 常量
# ============================================================
TYPE_SIZE = {
    'u8':1,'uint8_t':1,'int8_t':1,'char':1,'bool':1,
    'u16':2,'uint16_t':2,'int16_t':2,
    'u32':4,'uint32_t':4,'int32_t':4,
    's32':4,'int':4,
    'float':4,'double':8,'int64_t':8,'uint64_t':8,
}
# C 结构体对齐规则 (ARM EABI / x86)
TYPE_ALIGN = {
    'u8':1,'uint8_t':1,'int8_t':1,'char':1,'bool':1,
    'u16':2,'uint16_t':2,'int16_t':2,
    'u32':4,'uint32_t':4,'int32_t':4,
    's32':4,'int':4,
    'float':4,'double':8,'int64_t':8,'uint64_t':8,
}

def _align_offset(byte_offset, align):
    """返回对齐后的字节偏移"""
    if byte_offset % align != 0:
        return byte_offset + align - (byte_offset % align)
    return byte_offset

def _struct_alignment(body_text, typedefs, macros):
    """计算 struct body 的最大成员对齐值"""
    max_align = 1
    for part in split_toplevel(body_text):
        part = part.strip()
        if not part:
            continue
        if re.match(r'u(8|16|32|int)\s+Data_(8|16|32)\s*\[', part):
            continue
        # skip leading comments
        _clean_lines = part.split('\n')
        while _clean_lines and (re.match(r'^\s*//', _clean_lines[0]) or _clean_lines[0].strip() == ''):
            _clean_lines.pop(0)
        _clean_part = '\n'.join(_clean_lines).strip()
        code, _ = extract_comment(_clean_part)
        fl = parse_field_decl(code)
        align = _field_decl_alignment(fl, typedefs, macros, body_text)
        if align > max_align:
            max_align = align
    return max_align

def _field_decl_alignment(fl, typedefs, macros, body_text=''):
    """计算字段声明的对齐值"""
    max_a = 1
    for ftype, names in fl:
        if ftype in TYPE_ALIGN:
            max_a = max(max_a, TYPE_ALIGN[ftype])
        elif ftype.startswith('struct ') or ftype.startswith('union '):
            # Inline struct/union: the alignment is handled inline, take conservative 4
            max_a = max(max_a, 4)
        elif ftype in typedefs:
            td = typedefs[ftype]
            td_body = '\n'.join(td['body'][1:])
            a = _struct_alignment(td_body, typedefs, macros)
            max_a = max(max_a, a)
        else:
            max_a = max(max_a, 4)
    return max_a
TYPE_MCGS = {
    'u8':       ('4WUB','WUB','SINGLE','16位 无符号二进制'),
    'uint8_t':  ('4WUB','WUB','SINGLE','16位 无符号二进制'),
    'int8_t':   ('4WUB','WUB','SINGLE','16位 无符号二进制'),
    'char':     ('4WUB','WUB','SINGLE','16位 无符号二进制'),
    'bool':     ('4WUB','WUB','SINGLE','16位 无符号二进制'),
    'u16':      ('4WUB','WUB','SINGLE','16位 无符号二进制'),
    'uint16_t': ('4WUB','WUB','SINGLE','16位 无符号二进制'),
    'int16_t':  ('4WUB','WUB','SINGLE','16位 无符号二进制'),
    'u32':      ('4DUB','DUB','SINGLE','32位 无符号二进制'),
    'uint32_t': ('4DUB','DUB','SINGLE','32位 无符号二进制'),
    'int32_t':  ('4DB', 'DB', 'SINGLE','32位 有符号二进制'),
    's32':      ('4DB', 'DB', 'SINGLE','32位 有符号二进制'),
    'int':      ('4DB', 'DB', 'SINGLE','32位 有符号二进制'),
    'float':    ('4DF', 'DF', 'SINGLE','32位 浮点数'),
    'double':   ('4DF', 'DF', 'SINGLE','64位 浮点数'),
    'int64_t':  ('4DF', 'DF', 'SINGLE','64位 浮点数'),
    'uint64_t': ('4DF', 'DF', 'SINGLE','64位 浮点数'),
}
SKIP_NAMES = {'Data_16','Data_8','Data_32','res','Res','ress','Ress','Resss','RESSSS','res2','pos'}
# 内部硬跳过：这些是系统占位名，用户不可配置，永远跳过
HARD_SKIP = {'Data_16','Data_8','Data_32','res','Res','ress','Ress','Resss','RESSSS','res2'}
# 用户可配置的软跳过：有地址注释则保留，无注释才跳过
DEFAULT_USER_SKIP = {'pos','speed'}
USER_SKIP = set(DEFAULT_USER_SKIP)

import json as _json

def _user_config_dir():
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    path = os.path.join(base, 'ModbusAddressExporter')
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return os.path.dirname(os.path.abspath(__file__))
    return path

_SKIP_CONFIG_FILE = os.path.join(_user_config_dir(), 'skip_config.json')

def load_skip_config():
    global USER_SKIP
    try:
        if os.path.exists(_SKIP_CONFIG_FILE):
            with open(_SKIP_CONFIG_FILE, 'r', encoding='utf-8') as f:
                cfg = _json.load(f)
            USER_SKIP = set(cfg.get('user_skip', []))
            return True
    except Exception:
        pass
    USER_SKIP = set(DEFAULT_USER_SKIP)
    return False

def save_skip_config(user_list=None):
    if user_list is None: user_list = USER_SKIP
    cfg = {'user_skip': sorted([n for n in user_list if n.strip()])}
    with open(_SKIP_CONFIG_FILE, 'w', encoding='utf-8') as f:
        _json.dump(cfg, f, ensure_ascii=False, indent=2)

def reset_skip_config():
    global USER_SKIP
    USER_SKIP = set(DEFAULT_USER_SKIP)
    if os.path.exists(_SKIP_CONFIG_FILE): os.remove(_SKIP_CONFIG_FILE)

load_skip_config()

# MCGS Pro 元数据头
_META_LINE1 = b'\xd7\xe9\xcc\xac\xc9\xe8\xb1\xb8\xc3\xfb\xb3\xc6:\xc9\xe8\xb1\xb80'
_META_LINE2 = b'\xc7\xfd\xb6\xaf\xbf\xe2\xce\xc4\xbc\xfe\xc2\xb7\xbe\xb6:d:\\software\\mcgs_6391\\mcgspro\\program\\drivers\\\xcd\xa8\xd3\xc3\xc9\xe8\xb1\xb8\\modbus\\modbusrtubasezero\\modbusrtubasezero.ui'
_META_LINE3 = b'\xc7\xfd\xb6\xaf\xb9\xb9\xbc\xfe\xc3\xfb\xb3\xc6:ModbusRTU_\xb5\xd8\xd6\xb7\xb4\xd30\xbf\xaa\xca\xbc_\xb4\xae\xbf\xda'
_META_LINE4 = b'\xc7\xfd\xb6\xaf\xb9\xb9\xbc\xfe\xb0\xe6\xb1\xbe:7.006'
MCGS_META_BYTES = b'\r\n'.join([_META_LINE1, _META_LINE2, _META_LINE3, _META_LINE4]) + b'\r\n'

_COL_HEADER_PARTS = (
    b'\xcd\xa8\xb5\xc0\xba\xc5,',
    b'\xb1\xe4\xc1\xbf\xc3\xfb,',
    b'\xb1\xe4\xc1\xbf\xc0\xe0\xd0\xcd,',
    b'\xcd\xa8\xb5\xc0\xc3\xfb\xb3\xc6,',
    b'\xb6\xc1\xd0\xb4\xc0\xe0\xd0\xcd,',
    b'\xbc\xc4\xb4\xe6\xc6\xf7\xc3\xfb\xb3\xc6,',
    b'\xca\xfd\xbe\xdd\xc0\xe0\xd0\xcd,',
    b'\xbc\xc4\xb4\xe6\xc6\xf7\xb5\xd8\xd6\xb7,',
    b'\xb5\xd8\xd6\xb7\xc6\xab\xd2\xc6,',
    b'\xcd\xa8\xb5\xc0\xb2\xc9\xbc\xaf\xc6\xb5\xb4\xce,',
    b'\xcd\xa8\xb5\xc0\xb4\xa6\xc0\xed'
)
COL_HEADER_BYTES = b''.join(_COL_HEADER_PARTS)


# ============================================================
# CsvRow
# ============================================================
class CsvRow:
    __slots__ = ('idx','vname','vtype','ch_name','rw','reg_area',
                 'comment','reg_addr','reg_offset','freq','wait_time')
    def __init__(self, idx, vname, vtype, ch_name, rw, reg_area,
                 comment, reg_addr, reg_offset='', freq='1', wait_time=''):
        self.idx = idx; self.vname = vname; self.vtype = vtype
        self.ch_name = ch_name; self.rw = rw; self.reg_area = reg_area
        self.comment = comment; self.reg_addr = reg_addr
        self.reg_offset = reg_offset; self.freq = freq; self.wait_time = wait_time

    def to_list(self):
        return [str(self.idx), self.vname, self.vtype,
                f'{self.rw}{self.ch_name}', self.rw, self.reg_area,
                self.comment, self.reg_addr, self.reg_offset, self.freq, self.wait_time]

    @property
    def key(self):
        """唯一标识: (寄存器地址, 位号)"""
        parts = str(self.reg_addr).split('_')
        try:
            addr = int(parts[0])
        except ValueError:
            return (None, None)
        bit = int(parts[1]) if len(parts) > 1 else None
        if bit is None:
            m = re.match(r'D\d+_(\d+)$', self.vname)
            if m:
                bit = int(m.group(1))
        return (addr, bit)


# ============================================================
# 文件读取
# ============================================================
def read_header_file(filepath):
    with open(filepath, 'rb') as f:
        raw = f.read()
    for enc in ['gb18030', 'gbk', 'cp936', 'utf-8', 'utf-8-sig', 'latin-1']:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode('latin-1')

def read_file_smart(filepath):
    with open(filepath, 'rb') as f:
        raw = f.read()
    for enc in ['utf-8-sig', 'utf-8', 'gb18030', 'gbk', 'cp936', 'latin-1']:
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode('latin-1'), 'latin-1'

def _read_template_prefix(template_path):
    """读取模板前 5 行（4 行元数据 + 列头），原样保留字节。

    MCGS 导入时会校验“驱动库文件路径”等元数据；这里必须沿用模板
    自己的路径，不能写死某一台电脑的安装目录。
    """
    if not template_path or not os.path.isfile(template_path):
        return None
    try:
        with open(template_path, 'rb') as f:
            raw = f.read()
    except OSError:
        return None
    nl = b'\r\n' if b'\r\n' in raw else b'\n'
    lines = raw.split(nl)
    header_idx = None
    for i, line in enumerate(lines[:20]):
        # "通道号" 的 GBK 字节
        if b'\xcd\xa8\xb5\xc0\xba\xc5' in line:
            header_idx = i
            break
    if header_idx is None:
        if len(lines) < 5:
            return None
        header_idx = 4
    return nl.join(lines[:header_idx + 1]) + nl


def write_csv_smart(rows, filepath, encoding='gb18030', template_path=None):
    data_buf = io.BytesIO()
    for r in rows:
        line = ','.join(r.to_list()) + '\r\n'
        data_buf.write(line.encode(encoding, errors='replace'))
    data_bytes = data_buf.getvalue()
    prefix = _read_template_prefix(template_path)
    if prefix is None:
        prefix = MCGS_META_BYTES + COL_HEADER_BYTES + b'\r\n'
    try:
        with open(filepath, 'wb') as f:
            f.write(prefix)
            f.write(data_bytes)
    except PermissionError:
        base, ext = os.path.splitext(filepath)
        import time
        alt = f'{base}_{time.strftime("%H%M%S")}{ext}'
        with open(alt, 'wb') as f:
            f.write(prefix)
            f.write(data_bytes)
        print(f'注意: 原文件被占用，已另存为 {os.path.basename(alt)}')
        return alt
    return filepath

def read_existing_csv(filepath):
    text, _ = read_file_smart(filepath)
    lines = text.strip().split('\n')
    if not lines:
        return {}, [], None
    if lines[0] and lines[0][0] == '﻿':
        lines[0] = lines[0][1:]
    data_start = 0
    for i, line in enumerate(lines):
        if '通信通道' in line or '通道号' in line:
            data_start = i
            break
    reader = csv.reader(lines[data_start:])
    header = next(reader, None)
    if not header:
        return {}, [], None
    existing = {}
    order = []
    for row in reader:
        if len(row) < 8:
            continue
        anum = row[7].strip() if len(row) > 7 else ''
        parts = anum.split('_')
        try:
            addr = int(parts[0])
        except ValueError:
            continue
        bit = int(parts[1]) if len(parts) > 1 else None
        if bit is None:
            vname = row[1].strip() if len(row) > 1 else ''
            m = re.match(r'D\d+_(\d+)$', vname)
            if m:
                bit = int(m.group(1))
            else:
                ch_name = row[3].strip() if len(row) > 3 else ''
                cm = re.search(r'4\d+_(\d+)', ch_name)
                if cm and bit is None:
                    bit = int(cm.group(1))
        key = (addr, bit)
        if key not in existing:
            existing[key] = []
        sub_idx = len(existing[key])
        existing[key].append(row)
        order.append((key, sub_idx))
    return existing, order, header


def check_csv_health(filepath):
    """扫描CSV健康问题，返回警告列表。检查：重复通道号、过大间隙、空数据类型"""
    warnings = []
    text, enc = read_file_smart(filepath)
    lines = text.strip().split('\n')
    data_start = 0
    for i, line in enumerate(lines):
        if '通信通道' in line or '通道号' in line:
            data_start = i; break
    if data_start == 0:
        return ['无法识别CSV表头']

    reader = csv.reader(lines[data_start:])
    next(reader, None)  # skip header
    channels, addrs, types = [], [], []
    for row in reader:
        if len(row) < 8: continue
        try: channels.append(int(row[0]))
        except: channels.append(None)
        addrs.append(row[7])
        types.append(row[2] if len(row) > 2 else '?')

    # 重复通道号
    from collections import Counter
    dupes = [ch for ch, cnt in Counter(channels).items() if cnt > 1]
    if dupes:
        warnings.append(f'重复通道号 ({len(dupes)} 处): {dupes[:5]}...' if len(dupes) > 5 else f'重复通道号: {dupes}')

    # 大间隙 ( >1000 )
    for i in range(1, len(channels)):
        if channels[i] is not None and channels[i-1] is not None:
            gap = channels[i] - channels[i-1]
            if gap > 1000:
                warnings.append(f'通道{channels[i-1]}→{channels[i]} 间隙={gap}')

    # 空数据类型
    empty_dt = [channels[i] for i, t in enumerate(types) if not t or t.strip() == '']
    if empty_dt:
        warnings.append(f'空数据类型 ({len(empty_dt)} 处): 通道{empty_dt[:5]}...' if len(empty_dt) > 5 else f'空数据类型: 通道{empty_dt}')

    return warnings


def backup_file(filepath):
    """生成 _backup.csv 备份文件，成功返回备份路径"""
    if not os.path.exists(filepath):
        return None
    base, ext = os.path.splitext(filepath)
    bak = f'{base}_backup{ext}'
    import shutil
    shutil.copy2(filepath, bak)
    return bak


# ============================================================
# 文本预处理与解析工具（复用自旧版，已验证可靠）
# ============================================================
def preprocess_lines(text):
    text = text.replace('\r', '')
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.DOTALL)
    text = re.sub(r'\\\s*\n', ' ', text)
    return [l for l in text.split('\n') if l.strip()]

def extract_comment(line):
    ins = False
    for i, ch in enumerate(line):
        if ch == '"' and (i == 0 or line[i-1] != '\\'):
            ins = not ins
        if not ins and ch == '/' and i+1 < len(line) and line[i+1] == '/':
            return line[:i].rstrip(), line[i+2:].strip()
    return line.rstrip(), ''

def parse_addr(ctext):
    if not ctext:
        return None, None, None, ''
    t = ctext.strip()
    m = re.match(r'(\d+)\.(\d+)\s*(.*)', t)
    if m:
        return int(m.group(1)), None, int(m.group(2)), m.group(3).strip()
    m = re.match(r'(\d+)\s*-\s*(\d+)\s*(.*)', t)
    if m:
        return int(m.group(1)), int(m.group(2)), None, m.group(3).strip()
    m = re.match(r'(\d+)\s*-\s*$', t)
    if m:
        return int(m.group(1)), None, None, ''
    all_nums = [int(x) for x in re.findall(r'\d+', t)]
    if not all_nums:
        return None, None, None, t
    large_nums = [n for n in all_nums if n >= 100]
    if large_nums:
        if all_nums[0] >= 100:
            addr = all_nums[0]
        else:
            addr = max(large_nums)
    else:
        addr = all_nums[0]
    if 0 <= addr <= 65535:
        return addr, None, None, ''
    return None, None, None, t

def parse_field_decl(code):
    code = code.strip().rstrip(';').strip()
    if not code:
        return []
    # 位域声明: type name : N (如 u32 FUN_FirstWire : 1)
    bm = re.match(r'((?:\w+\s+)*\w+)\s+(\w+)\s*:\s*(\d+)\s*$', code)
    if bm:
        tp = bm.group(1).strip().split()[-1]
        return [(tp, [(bm.group(2), None, int(bm.group(3)))])]
    m = re.match(r'(struct|union)\s+(\w+)\s+(.+)', code)
    if m:
        tp = f'{m.group(1)} {m.group(2)}'
        decls = m.group(3)
    else:
        m = re.match(r'((?:\w+\s+)*\w+)\s+([^*].*)$', code)
        if not m:
            return []
        tp = m.group(1).strip().split()[-1]
        for p in ('const ', 'volatile '):
            if tp.startswith(p):
                tp = tp[len(p):]
        decls = m.group(2).strip()
    names = []
    for d in re.split(r'\s*,\s*', decls):
        d = d.strip()
        arr = bit = nm = None
        dm = re.match(r'(\w+)\s*\[([^\]]+)\]', d)
        bm = re.match(r'(\w+)\s*:\s*(\d+)', d)
        sm = re.match(r'(\w+)', d)
        if dm: nm, arr = dm.group(1), dm.group(2)
        elif bm: nm, bit = bm.group(1), int(bm.group(2))
        elif sm: nm = sm.group(1)
        if nm:
            names.append((nm, arr, bit))
    return [(tp, names)]

def split_toplevel(text):
    parts = []; depth = 0; cur = []; i = 0
    while i < len(text):
        ch = text[i]
        # skip // line comments to avoid splitting on ; inside comments
        if ch == '/' and i+1 < len(text) and text[i+1] == '/' and depth == 0:
            while i < len(text) and text[i] != '\n':
                cur.append(text[i]); i += 1
            continue
        if ch == '{': depth += 1
        elif ch == '}': depth -= 1
        elif ch == ';' and depth == 0:
            cur.append(ch)
            i += 1
            while i < len(text) and text[i] != '\n':
                cur.append(text[i]); i += 1
            parts.append(''.join(cur)); cur = []
            continue
        cur.append(ch); i += 1
    rem = ''.join(cur).strip()
    if rem: parts.append(rem)
    return parts

def extract_braces(lines, start_idx):
    depth = 0; started = False; result = []
    for i in range(start_idx, len(lines)):
        for ch in lines[i]:
            if ch == '{': depth += 1; started = True
            elif ch == '}':
                depth -= 1
                if depth == 0 and started:
                    return result, i
        if started and depth >= 1:
            result.append(lines[i])
    return result, len(lines)-1

def extract_brace_block(text, start_pos=0):
    """从 text 中指定位置提取 { } 块内容(不含最外层花括号)"""
    depth = 0; started = False; start = None
    for i in range(start_pos, len(text)):
        if text[i] == '{':
            depth += 1
            if not started:
                started = True
                start = i + 1
        elif text[i] == '}':
            depth -= 1
            if depth == 0 and started:
                return text[start:i], i
    return '', len(text)-1

def resolve_int(spec, macros):
    if spec is None: return 1
    if isinstance(spec, int): return spec
    try: return int(spec)
    except (ValueError, TypeError):
        if spec in macros:
            try: return int(macros[spec])
            except (ValueError, TypeError): pass
    # 尝试简单表达式: MACRO / 2  或  MACRO * N
    if isinstance(spec, str):
        m = re.match(r'(\w+)\s*/\s*(\d+)\s*$', spec.strip())
        if m:
            base = resolve_int(m.group(1), macros)
            if base > 1:
                return base // int(m.group(2))
        m = re.match(r'(\w+)\s*\*\s*(\d+)\s*$', spec.strip())
        if m:
            base = resolve_int(m.group(1), macros)
            if base > 1:
                return base * int(m.group(2))
    return 1


# ============================================================
# 解析 typedef struct/union
# ============================================================
def parse_typedefs(lines):
    td = {}
    i = 0
    while i < len(lines):
        m = re.match(r'typedef\s+(struct|union)\s*', lines[i].strip())
        if m:
            kind = m.group(1)
            block, end = extract_braces(lines, i)
            if block and end < len(lines):
                last = lines[end].strip()
                tm = re.search(r'.*\}\s*(\w+)\s*;', last, re.DOTALL)
                if tm:
                    td[tm.group(1)] = {'kind': kind, 'body': block}
            i = end + 1
        else:
            i += 1
    return td


# ============================================================
# 宏提取
# ============================================================
def extract_macros(lines):
    macros = {}
    for line in lines:
        m = re.match(r'#define\s+(\w+)\s+(.+)', line.strip())
        if m:
            val = m.group(2).strip()
            if '//' in val:
                val = val[:val.index('//')].strip()
            try: macros[m.group(1)] = int(val)
            except (ValueError, TypeError): pass
    return macros


# ============================================================
# 核心：找到三个User.Data struct体
# ============================================================
def find_user_struct_bodies(lines, macros):
    """
    返回 (gur_body, guw_body, gus_body) 三组数据，
    每组为 (struct_body_text, base_addr, section_name)
    """
    # 1. 计算三个user分区的寄存器基址
    sys_read_len = macros.get('SYSREADLEN', 1000)
    user_read_len = macros.get('USERREADLEN', 1000)
    sys_write_len = macros.get('SYSWRITELEN', 1000)
    user_write_len = macros.get('USERWRITELEN', 1000)
    sys_save_len = macros.get('SYSSAVELEN', 4000)

    gur_base = sys_read_len // 2          # 500
    guw_base = (sys_read_len + user_read_len + sys_write_len) // 2  # 1500
    gus_base = (sys_read_len + user_read_len + sys_write_len + user_write_len + sys_save_len) // 2  # 4000

    # 2. 找到 GlobalDataDef union
    gd_start = None
    for i, line in enumerate(lines):
        if 'typedef' in line and 'union' in line:
            _, end_i = extract_braces(lines, i)
            if end_i < len(lines) and 'GlobalDataDef' in lines[end_i]:
                gd_start, gd_end = i, end_i
                break
    if gd_start is None:
        raise SystemExit("错误: 找不到 GlobalDataDef union")

    union_text = '\n'.join(lines[gd_start:gd_end+1])

    # 3. 找到 SpaceType struct
    m = re.search(r'struct\s*(\{.*\})\s*SpaceType', union_text, re.DOTALL)
    if not m:
        raise SystemExit("错误: 找不到 SpaceType struct")

    space_body = m.group(1)[1:-1]  # 去掉最外层 {}

    # 4. 按分号分割顶层，找到 Read/Write/Save 各区段
    sections = split_toplevel(space_body)

    results = []
    target_secs = {
        'Read': ('GUR', gur_base),
        'Write': ('GUW', guw_base),
        'Save': ('GUS', gus_base),
    }

    for sec_text in sections:
        sec_text = sec_text.strip()
        if not sec_text:
            continue
        sm = re.search(r'.*\}\s*(\w+)\s*;', sec_text, re.DOTALL)
        if not sm:
            continue
        sec_name = sm.group(1)
        if sec_name not in target_secs:
            continue

        section_tag, base_addr = target_secs[sec_name]

        # 找到该区段内的 User union → Data struct
        # Read/Write/Save 内部结构:
        #   struct {
        #     union { ... } Sys;
        #     union { ... u16 Data_16[...]; struct { ... } Data; } User;
        #   } Read/Write/Save;

        # 提取区段body (去掉最外层)
        bm = re.search(r'\{\s*', sec_text)
        if not bm:
            continue
        sec_body = sec_text[bm.end():sec_text.rindex('}')]

        # 在sec_body中找 User union
        user_body = _find_named_block(sec_body, 'User')
        if not user_body:
            continue

        # 在User union中找 Data struct
        data_body = _find_named_block(user_body, 'Data')
        if not data_body:
            # 可能是直接结构体，尝试展开
            data_body = user_body

        results.append((data_body, base_addr, section_tag))

    # 返回 dict: {section_tag: (body, base_addr)}
    return {tag: (body, base) for body, base, tag in results}


def _find_named_block(text, target_name):
    """在text中找到名为target_name的union/struct块，返回其内部body"""
    parts = split_toplevel(text)
    for part in parts:
        part = part.strip()
        if not part:
            continue
        _nocmt = re.sub(r'//[^\n]*', '', part).strip()
        # 匹配: union { ... } User; 或 struct { ... } Data;
        m = re.search(r'.*\}\s*(\w+)\s*;', _nocmt, re.DOTALL)
        if m and m.group(1) == target_name:
            bm = re.search(r'\{\s*', part)
            if bm:
                inner = part[bm.end():part.rindex('}')]
                return inner
        # 递归进入嵌套块
        bm = re.search(r'\{\s*', part)
        if bm:
            inner = part[bm.end():part.rindex('}')]
            result = _find_named_block(inner, target_name)
            if result:
                return result
    return ''


# ============================================================
# 递归遍历 struct 体，收集字段信息
# ============================================================
class FieldInfo:
    """字段信息"""
    __slots__ = ('name','c_type','register_addr','bit_index','bit_width',
                 'comment','comment_addr','comment_end_addr','comment_bit',
                 'rw','section','array_index','array_total','is_bitfield_parent')
    def __init__(self, name, c_type, register_addr, rw, section,
                 bit_index=None, bit_width=None, comment='',
                 comment_addr=None, comment_end_addr=None, comment_bit=None,
                 array_index=None, array_total=None, is_bitfield_parent=False):
        self.name = name
        self.c_type = c_type
        self.register_addr = register_addr
        self.bit_index = bit_index
        self.bit_width = bit_width
        self.comment = comment
        self.comment_addr = comment_addr
        self.comment_end_addr = comment_end_addr
        self.comment_bit = comment_bit
        self.rw = rw
        self.section = section
        self.array_index = array_index
        self.array_total = array_total
        self.is_bitfield_parent = is_bitfield_parent


def _typedef_first_addr(td_body):
    """获取typedef体首个字段的注释地址，用于与实例地址比对"""
    for part in split_toplevel(td_body):
        part = part.strip()
        if not part:
            continue
        if re.match(r'u(8|16|32|int)\s+Data_(8|16|32)\s*\[', part):
            continue
        _clean_lines = part.split('\n')
        while _clean_lines and (re.match(r'^\s*//', _clean_lines[0]) or _clean_lines[0].strip() == ''):
            _clean_lines.pop(0)
        _clean_part = '\n'.join(_clean_lines).strip()
        _, cmt = extract_comment(_clean_part)
        ai = parse_addr(cmt)
        if ai[0] is not None:
            return ai[0]
    return None


def _strip_typedef_body(td_body_lines):
    """从 parse_typedefs 的 body 列表中提取内部文本（已无外层大括号）"""
    return '\n'.join(td_body_lines[1:])


def _traverse_struct_body(body_text, base_addr, typedefs, macros, rw, section,
                          byte_offset=0, name_prefix=''):
    """
    递归遍历 struct/union 体，yield FieldInfo。
    byte_offset: 当前在所属struct内的字节偏移
    """
    parts = split_toplevel(body_text)
    max_field_align = 1  # 跟踪最大对齐，用于struct尾填充
    for part in parts:
        part = part.strip()
        if not part:
            continue

        # 跳过Data_NN占位数组
        if re.match(r'u(8|16|32|int)\s+Data_(8|16|32)\s*\[', part):
            continue

        # 去掉前导纯注释行（//xxx），这些行没有;导致split_toplevel把注释和
        # 后续struct粘在一起（如 "//功能控制\nstruct {...} allfun;"）
        _clean_lines = part.split('\n')
        while _clean_lines and (re.match(r'^\s*//', _clean_lines[0]) or _clean_lines[0].strip() == ''):
            _clean_lines.pop(0)
        _clean_part = '\n'.join(_clean_lines).strip()

        # 从清理后的文本提取 code/comment（必须在去前导注释之后）
        code, comment = extract_comment(_clean_part)

        # 解析注释地址
        ai = parse_addr(comment)
        comment_addr, comment_end_addr, comment_bit, _ = ai
        # 过滤假地址：注释中提取到<100的数字视为状态码等非地址注释
        if comment_addr is not None and comment_addr < 100:
            comment_addr = None

        # 跳过保留字段：硬跳过始终跳，用户名单无注释才跳（偏移照常累加，需对齐）
        fl_check = parse_field_decl(code)
        field_align = _field_decl_alignment(fl_check, typedefs, macros)
        skip_this = False
        for ftype, nms in fl_check:
            for nm, arr_spec, _ in nms:
                sz = TYPE_SIZE.get(ftype, 4)
                cnt = resolve_int(arr_spec, macros) if arr_spec else 1
                if nm in HARD_SKIP:
                    byte_offset = _align_offset(byte_offset, field_align)
                    skip_this = True; byte_offset += sz * cnt; break
                if nm in USER_SKIP and comment_addr is None:
                    byte_offset = _align_offset(byte_offset, field_align)
                    skip_this = True; byte_offset += sz * cnt; break
            if skip_this: break
        if skip_this:
            continue

        # C结构体对齐填充
        byte_offset = _align_offset(byte_offset, field_align)
        if field_align > max_field_align:
            max_field_align = field_align

        # 预处理去除所有 // 行注释（用于struct/union匹配）
        _code_nocmt = re.sub(r'//[^\n]*', '', _clean_part).strip()

        # ---- struct 声明: struct { ... } Name; ----
        m_struct = re.match(r'struct\s*\{', _code_nocmt)
        if m_struct:
            inner_body, _ = extract_brace_block(part)
            # 获取struct名称 — 匹配最后一个 } Name; 确保取到最外层名称
            sm = re.search(r'.*\}\s*(\w+)\s*;', _code_nocmt, re.DOTALL)
            struct_name = sm.group(1) if sm else ''

            # 检查是否为位域结构体（所有直接子字段都是 :N 位域声明，无嵌套struct/union）
            _inner_parts = split_toplevel(inner_body)
            # 去掉每个子部分的前导注释行再判断（防止 //注释 遮住 struct 关键字）
            _clean_iparts = []
            for _p in _inner_parts:
                _pl = _p.split('\n')
                while _pl and (re.match(r'^\s*//', _pl[0]) or _pl[0].strip() == ''):
                    _pl.pop(0)
                _clean_iparts.append('\n'.join(_pl).strip())
            _nested_structs = any(re.match(r'(?:struct|union)\s*[\{/]', p) for p in _clean_iparts if p)
            _has_bf_decls = any(re.search(r':\s*\d+', p) for p in _clean_iparts if p)
            has_bitfields = (not _nested_structs) and _has_bf_decls

            if has_bitfields:
                # 检测位域的实际基础类型 (u8/u16/u32)
                bf_type = 'u32'
                for p in _inner_parts:
                    p = p.strip()
                    if not p:
                        continue
                    fl_bf = parse_field_decl(p)
                    if fl_bf and fl_bf[0][1]:
                        bf_type = fl_bf[0][0]
                        break
                bf_size = TYPE_SIZE.get(bf_type, 4)

                reg = base_addr + byte_offset // 2
                yield FieldInfo(
                    name=f'{name_prefix}{struct_name}' if struct_name else name_prefix.rstrip('.'),
                    c_type=bf_type, register_addr=reg, rw=rw, section=section,
                    comment=comment, comment_addr=comment_addr,
                    is_bitfield_parent=True
                )
                for bf in _traverse_bitfield_struct(inner_body, reg, rw, section,
                                                     comment, name_prefix):
                    yield bf
                byte_offset += bf_size
            else:
                # 普通struct → 递归
                start_offset = byte_offset
                for fi in _traverse_struct_body(inner_body, base_addr, typedefs,
                                                 macros, rw, section,
                                                 byte_offset, f'{name_prefix}{struct_name}.' if struct_name else name_prefix):
                    yield fi
                # 计算struct体大小
                struct_size = _calc_body_size(inner_body, typedefs, macros)
                byte_offset = start_offset + struct_size
            continue

        # ---- union 声明 ----
        m_union = re.match(r'union\s*\{', _code_nocmt)
        if m_union:
            inner_body, _ = extract_brace_block(part)
            start_offset = byte_offset
            max_union_size = _max_data_array_size(inner_body, macros)

            # 遍历union内部成员
            for up in split_toplevel(inner_body):
                up = up.strip()
                if not up:
                    continue
                # 跳过Data_NN占位数组
                if re.match(r'u(8|16|32|int)\s+Data_(8|16|32)\s*\[', up):
                    continue

                # 内联struct（先去掉行注释，兼容 "struct // 4000-4100 { ... }" 的写法）
                _up_nocmt = re.sub(r'//[^\n]*', '', up).strip()
                sm2 = re.match(r'struct\s*\{', _up_nocmt)
                if sm2:
                    real_body, _ = extract_brace_block(up)
                    if real_body:
                        for fi in _traverse_struct_body(real_body, base_addr, typedefs,
                                                         macros, rw, section,
                                                         start_offset, name_prefix):
                            yield fi
                        real_size = _calc_body_size(real_body, typedefs, macros)
                        if real_size > max_union_size:
                            max_union_size = real_size
                    continue

                # typedef数组成员 (如 hole_type hole[40];)
                _clean_up = re.sub(r'//[^\n]*', '', up).strip()
                fl_up = parse_field_decl(_clean_up)
                for ftype, names in fl_up:
                    if ftype in typedefs:
                        td = typedefs[ftype]
                        td_body = '\n'.join(td['body'][1:])
                        td_sz = _calc_body_size(td_body, typedefs, macros)
                        for fn, arr_spec, _ in names:
                            cnt = resolve_int(arr_spec, macros) if arr_spec else 1
                            member_sz = td_sz * cnt
                            if member_sz > max_union_size:
                                max_union_size = member_sz
                            # 生成第一个数组成员的字段（union只展开一份）
                            for i in range(cnt):
                                soff = start_offset + i * td_sz
                                for fi in _traverse_struct_body(td_body, base_addr, typedefs,
                                                                 macros, rw, section,
                                                                 soff, f'{name_prefix}{fn}[{i}].'):
                                    fi.array_index = i
                                    fi.array_total = cnt
                                    yield fi

            byte_offset = start_offset + max_union_size
            continue

        # ---- 解析字段声明（一次性） ----
        fl = parse_field_decl(code)

        # ---- struct/union TypeName 引用 (如 struct AxisData axis[50];) ----
        m_typedef = re.match(r'(struct|union)\s+(\w+)\s+', _code_nocmt)
        if m_typedef:
            td_name = m_typedef.group(2)
            if td_name in typedefs:
                td = typedefs[td_name]
                td_body = '\n'.join(td['body'][1:])  # body[0]是{，已跳过；外层}不在body中
                td_first = _typedef_first_addr(td_body)
                if comment_addr is not None and td_first is not None and comment_addr == td_first:
                    td_clean = td_body
                else:
                    td_clean = re.sub(r'//[^\n]*', '', td_body)
                for _, nms in fl:
                    for fn, arr_spec, bit_w in nms:
                        if arr_spec is not None:
                            cnt = resolve_int(arr_spec, macros)
                            elem_size = _calc_body_size(td_body, typedefs, macros)
                            for i in range(cnt):
                                start_off = byte_offset + i * elem_size
                                for fi in _traverse_struct_body(
                                    td_clean, base_addr, typedefs, macros, rw, section,
                                    start_off, f'{name_prefix}{fn}[{i}].'
                                ):
                                    fi.array_index = i
                                    fi.array_total = cnt
                                    yield fi
                            byte_offset += cnt * elem_size
                        else:
                            start_off = byte_offset
                            for fi in _traverse_struct_body(
                                td_clean, base_addr, typedefs, macros, rw, section,
                                start_off, f'{name_prefix}{fn}.'
                            ):
                                yield fi
                            byte_offset += _calc_body_size(td_body, typedefs, macros)
            continue

        # ---- 纯 typedef 引用 (如 TimeDef CurrTime;) ----
        has_plain_typedef = False
        for ftype, names in fl:
            if ftype not in TYPE_SIZE and ftype in typedefs:
                has_plain_typedef = True
                td = typedefs[ftype]
                td_body = '\n'.join(td['body'][1:])  # body[0]是{，已跳过；外层}不在body中
                td_first = _typedef_first_addr(td_body)
                if comment_addr is not None and td_first is not None and comment_addr == td_first:
                    td_body_clean = td_body
                else:
                    td_body_clean = re.sub(r'//[^\n]*', '', td_body)
                for fn, arr_spec, bit_w in names:
                    if arr_spec is not None:
                        cnt = resolve_int(arr_spec, macros)
                        elem_size = _calc_body_size(td_body, typedefs, macros)
                        for i in range(cnt):
                            start_off = byte_offset + i * elem_size
                            for fi in _traverse_struct_body(
                                td_body_clean, base_addr, typedefs, macros, rw, section,
                                start_off, f'{name_prefix}{fn}[{i}].'
                            ):
                                fi.array_index = i
                                fi.array_total = cnt
                                yield fi
                        byte_offset += cnt * elem_size
                    else:
                        start_off = byte_offset
                        for fi in _traverse_struct_body(
                            td_body_clean, base_addr, typedefs, macros, rw, section,
                            start_off, f'{name_prefix}{fn}.'
                        ):
                            yield fi
                        byte_offset += _calc_body_size(td_body, typedefs, macros)
        if has_plain_typedef:
            continue

        # ---- 基本字段声明 ----
        for ftype, names in fl:
            sz = TYPE_SIZE.get(ftype, 4)
            elem_regs = max(1, sz // 2)

            for name, arr_spec, bit_width in names:
                if name in SKIP_NAMES:
                    continue

                if bit_width is not None:
                    # 位域字段：已在has_bitfields分支处理，此处跳过
                    # 但裸位域（不在struct包裹内）仍需处理
                    reg = base_addr + byte_offset // 2
                    for b in range(bit_width):
                        bi = (comment_bit or 0) + b if comment_bit is not None else b
                        r = reg + bi // 16
                        bm = bi % 16
                        yield FieldInfo(
                            name=f'{name_prefix}{name}_{b}' if bit_width > 1 else f'{name_prefix}{name}',
                            c_type='u32', register_addr=r, bit_index=bm, bit_width=1,
                            rw=rw, section=section, comment=comment,
                            comment_addr=comment_addr
                        )
                    # 同时生成整寄存器条目
                    yield FieldInfo(
                        name=f'{name_prefix}{name}',
                        c_type='u32', register_addr=reg, rw=rw, section=section,
                        comment=comment, comment_addr=comment_addr,
                        is_bitfield_parent=True
                    )
                    byte_offset += sz
                    continue

                if arr_spec is not None:
                    cnt = resolve_int(arr_spec, macros)
                    for i in range(cnt):
                        reg = base_addr + (byte_offset + i * sz) // 2
                        # 仅首元素使用注释地址，后续元素不校验（避免噪音）
                        ca = comment_addr if i == 0 else None
                        cea = comment_end_addr if i == 0 else None
                        yield FieldInfo(
                            name=f'{name_prefix}{name}[{i}]',
                            c_type=ftype, register_addr=reg, rw=rw, section=section,
                            comment=comment, comment_addr=ca,
                            comment_end_addr=cea,
                            array_index=i, array_total=cnt
                        )
                    byte_offset += cnt * sz
                else:
                    reg = base_addr + byte_offset // 2
                    yield FieldInfo(
                        name=name_prefix + name,
                        c_type=ftype, register_addr=reg, rw=rw, section=section,
                        comment=comment, comment_addr=comment_addr,
                        comment_end_addr=comment_end_addr,
                        comment_bit=comment_bit
                    )
                    byte_offset += sz


def _traverse_bitfield_struct(body_text, parent_reg, rw, section, parent_comment, name_prefix):
    """遍历位域struct内部，生成每个位域的FieldInfo"""
    parts = split_toplevel(body_text)
    bit_offset = 0
    for part in parts:
        part = part.strip()
        if not part:
            continue
        code, comment = extract_comment(part)
        fl = parse_field_decl(code)
        for _, names in fl:
            for name, _, bit_width in names:
                if name in SKIP_NAMES:
                    continue
                if bit_width is not None:
                    for b in range(bit_width):
                        bi = bit_offset + b
                        r = parent_reg + bi // 16
                        bm = bi % 16
                        yield FieldInfo(
                            name=f'{name_prefix}{name}',
                            c_type='u32', register_addr=r, bit_index=bm, bit_width=1,
                            rw=rw, section=section,
                            comment=comment or parent_comment
                        )
                    bit_offset += bit_width


def _calc_body_size(body_text, typedefs, macros):
    """估算struct body的字节大小（含C对齐填充）"""
    total = 0
    max_align = 1
    for part in split_toplevel(body_text):
        part = part.strip()
        if not part:
            continue
        if re.match(r'u(8|16|32|int)\s+Data_(8|16|32)\s*\[', part):
            continue

        # 去掉前导纯注释行
        _clean_lines = part.split('\n')
        while _clean_lines and (re.match(r'^\s*//', _clean_lines[0]) or _clean_lines[0].strip() == ''):
            _clean_lines.pop(0)
        _clean_part = '\n'.join(_clean_lines).strip()

        code, _ = extract_comment(_clean_part)
        _code_nocmt = re.sub(r'//[^\n]*', '', _clean_part).strip()

        # struct { ... } Name;
        if re.match(r'struct\s*\{', _code_nocmt):
            inner_body, _ = extract_brace_block(part)
            _inner_parts = split_toplevel(inner_body)
            _clean_iparts = []
            for _p in _inner_parts:
                _pl = _p.split('\n')
                while _pl and (re.match(r'^\s*//', _pl[0]) or _pl[0].strip() == ''):
                    _pl.pop(0)
                _clean_iparts.append('\n'.join(_pl).strip())
            _nested = any(re.match(r'(?:struct|union)\s*[\{/]', p) for p in _clean_iparts if p)
            _bf = any(re.search(r':\s*\d+', p) for p in _clean_iparts if p)
            has_bf = (not _nested) and _bf
            if has_bf:
                # 检测位域基础类型以确定大小和对齐
                bf_type = 'u32'
                for p in _inner_parts:
                    p = p.strip()
                    if not p: continue
                    fl_bf = parse_field_decl(p)
                    if fl_bf and fl_bf[0][1]:
                        bf_type = fl_bf[0][0]; break
                bf_align = TYPE_ALIGN.get(bf_type, 4)
                total = _align_offset(total, bf_align)
                total += TYPE_SIZE.get(bf_type, 4)
                if bf_align > max_align: max_align = bf_align
            else:
                struct_align = _struct_alignment(inner_body, typedefs, macros)
                total = _align_offset(total, struct_align)
                total += _calc_body_size(inner_body, typedefs, macros)
                if struct_align > max_align: max_align = struct_align
            continue

        # union { ... } Name;
        if re.match(r'union\s*\{', _code_nocmt):
            inner_body, _ = extract_brace_block(part)
            max_sz = _max_data_array_size(inner_body, macros)
            union_align = 1
            for up in split_toplevel(inner_body):
                up = up.strip()
                if not up:
                    continue
                if re.match(r'u(8|16|32)\s+Data_', up):
                    continue
                # 内联struct
                sm2 = re.search(r'struct\s*\{', up)
                if sm2:
                    real_body, _ = extract_brace_block(up)
                    rs = _calc_body_size(real_body, typedefs, macros)
                    max_sz = max(max_sz, rs)
                    union_align = _struct_alignment(real_body, typedefs, macros)
                    continue
                # typedef数组成员 (如 hole_type hole[40];)
                _clean_up = re.sub(r'//[^\n]*', '', up).strip()
                fl_up = parse_field_decl(_clean_up)
                for ftype, names in fl_up:
                    if ftype in typedefs:
                        td = typedefs[ftype]
                        td_body = '\n'.join(td['body'][1:])
                        td_sz = _calc_body_size(td_body, typedefs, macros)
                        td_al = _struct_alignment(td_body, typedefs, macros)
                        for _, arr_spec, _ in names:
                            cnt = resolve_int(arr_spec, macros) if arr_spec else 1
                            max_sz = max(max_sz, td_sz * cnt)
                            if td_al > union_align:
                                union_align = td_al
            total = _align_offset(total, union_align)
            total += max_sz
            if union_align > max_align: max_align = union_align
            continue

        # 计算字段对齐
        fl = parse_field_decl(code)
        field_align = _field_decl_alignment(fl, typedefs, macros)
        total = _align_offset(total, field_align)
        if field_align > max_align: max_align = field_align

        # struct/union TypeName引用
        m_td = re.match(r'(struct|union)\s+(\w+)\s+', _code_nocmt)
        if m_td and m_td.group(2) in typedefs:
            td = typedefs[m_td.group(2)]
            td_body = '\n'.join(td['body'][1:])
            td_sz = _calc_body_size(td_body, typedefs, macros)
            for _, nms in fl:
                for _, arr_spec, _ in nms:
                    if arr_spec:
                        total += td_sz * resolve_int(arr_spec, macros)
                    else:
                        total += td_sz
            continue

        # 纯typedef引用 (如 TimeDef CurrTime;)
        has_typedef = False
        for ftype, names in fl:
            if ftype not in TYPE_SIZE and ftype in typedefs:
                has_typedef = True
                td = typedefs[ftype]
                td_body = '\n'.join(td['body'][1:])
                td_sz = _calc_body_size(td_body, typedefs, macros)
                for _, arr_spec, _ in names:
                    if arr_spec:
                        total += td_sz * resolve_int(arr_spec, macros)
                    else:
                        total += td_sz
        if has_typedef:
            continue

        # 基本字段
        for ftype, names in fl:
            sz = TYPE_SIZE.get(ftype, 4)
            for _, arr_spec, _ in names:
                cnt = resolve_int(arr_spec, macros) if arr_spec else 1
                total += sz * cnt

    # 结构体尾填充
    total = _align_offset(total, max_align)
    return total


def _max_data_array_size(union_body, macros):
    """计算union中Data_NN数组的字节大小"""
    max_sz = 0
    for part in split_toplevel(union_body):
        part = part.strip()
        m = re.match(r'(?:u(8|16|32|int)|float)\s+Data_(8|16|32)\s*\[([^\]]+)\]', part)
        if m:
            # group(1): u-suffix, group(2): Data_-suffix, group(3): array size
            type_match = re.match(r'((?:u8|u16|u32|int|float))\s+Data_', part)
            if type_match:
                elem_sz = TYPE_SIZE.get(type_match.group(1), 4)
                cnt_spec = m.group(3)
                cnt = resolve_int(cnt_spec, macros)
                max_sz = max(max_sz, elem_sz * cnt)
    return max_sz


# ============================================================
# 计算字段实际类型信息 (用于CSV生成)
# ============================================================
def _field_mcgs_info(fi):
    """返回 (reg_type_prefix, mcgs_type, mcgs_vtype, comment_text)
    例如: ('4DUB', 'DUB', 'SINGLE', '32位 无符号二进制')
    """
    if fi.bit_index is not None:
        return ('', '', 'INTEGER', f'通道的第{fi.bit_index:02d}位')

    ctype = fi.c_type
    if ctype in TYPE_MCGS:
        return TYPE_MCGS[ctype]
    # 默认
    return ('4DUB', 'DUB', 'SINGLE', '32位 无符号二进制')


def _make_csv_row(fi, row_idx):
    """从FieldInfo生成CsvRow"""
    prefix, mcgs, vtype, comment_text = _field_mcgs_info(fi)

    if fi.bit_index is not None:
        # 位变量
        vname = f'D{fi.register_addr}_{fi.bit_index}'
        ch_name = f'4{fi.register_addr:04d}_{fi.bit_index:02d}'
        reg_addr = str(fi.register_addr)
    else:
        vname = f'D{fi.register_addr}'
        ch_name = f'{prefix}{fi.register_addr:04d}'
        reg_addr = str(fi.register_addr)

    return CsvRow(
        idx=row_idx, vname=vname, vtype=vtype,
        ch_name=ch_name, rw=fi.rw,
        reg_area='[4区]输出寄存器',
        comment=comment_text,
        reg_addr=reg_addr,
        reg_offset='', freq='1', wait_time=''
    )


# ============================================================
# 地址校验
# ============================================================
class VerifyEntry:
    """校验条目"""
    __slots__ = ('field','status','calc_addr','comment_addr','user_choice')
    def __init__(self, field, status, calc_addr, comment_addr, user_choice=None):
        self.field = field
        self.status = status       # 'verified' | 'conflict' | 'unverified'
        self.calc_addr = calc_addr
        self.comment_addr = comment_addr
        self.user_choice = user_choice  # None | calc值 | comment值 | 'skip'

    @property
    def final_addr(self):
        if self.status == 'verified':
            return self.calc_addr
        if self.user_choice in (None, 'skip'):
            return None
        if isinstance(self.user_choice, int):
            return self.user_choice
        return self.calc_addr


def verify_fields(fields, auto_calc=False):
    """
    对所有FieldInfo执行地址校验。
    返回 (verified_entries, conflict_count, unverified_count)
    """
    entries = []
    conflict_cnt = 0
    unverified_cnt = 0

    for fi in fields:
        calc_addr = fi.register_addr
        comment_addr = fi.comment_addr

        if fi.bit_index is not None:
            entries.append(VerifyEntry(fi, 'verified', calc_addr, comment_addr))
            continue

        # 数组子元素(i>0)无独立注释，自动使用计算值
        if fi.array_index is not None and fi.array_index > 0:
            entries.append(VerifyEntry(fi, 'verified', calc_addr, comment_addr, calc_addr))
            continue

        if comment_addr is not None:
            if comment_addr == calc_addr:
                entries.append(VerifyEntry(fi, 'verified', calc_addr, comment_addr))
            else:
                conflict_cnt += 1
                choice = calc_addr if auto_calc else None
                entries.append(VerifyEntry(fi, 'conflict', calc_addr, comment_addr, choice))
        else:
            unverified_cnt += 1
            choice = calc_addr if auto_calc else None
            entries.append(VerifyEntry(fi, 'unverified', calc_addr, comment_addr, choice))

    return entries, conflict_cnt, unverified_cnt


def check_range_violations(fields, section_bases, macros):
    """检测越界地址。返回越界字段列表 [(field, comment_addr, valid_range)]"""
    violations = []
    ranges = {
        'GUR': (section_bases.get('GUR', 500),
                section_bases.get('GUR', 500) + macros.get('USERREADLEN', 1000) // 2 - 1),
        'GUW': (section_bases.get('GUW', 1500),
                section_bases.get('GUW', 1500) + macros.get('USERWRITELEN', 1000) // 2 - 1),
        'GUS': (section_bases.get('GUS', 4000),
                section_bases.get('GUS', 4000) + macros.get('USERSAVELEN', 4000) // 2 - 1),
    }
    for fi in fields:
        if fi.bit_index is not None:
            continue
        rng = ranges.get(fi.section)
        if not rng:
            continue
        lo, hi = rng
        # 检查计算地址
        if not (lo <= fi.register_addr <= hi):
            violations.append((fi, fi.register_addr, f'[{lo},{hi}]', 'calc'))
        # 检查注释地址
        if fi.comment_addr is not None and not (lo <= fi.comment_addr <= hi):
            violations.append((fi, fi.comment_addr, f'[{lo},{hi}]', 'comment'))
    return violations


def get_conflict_summary(entries, line_map=None):
    """获取冲突/未确认条目汇总列表，供GUI/CLI展示"""
    summary = []
    for i, e in enumerate(entries):
        if e.status in ('conflict', 'unverified'):
            ln = line_map.get(i, '') if line_map else ''
            summary.append({
                'name': e.field.name,
                'section': e.field.section,
                'calc': e.calc_addr,
                'comment': e.comment_addr,
                'status': e.status,
                'rw': e.field.rw,
                'ctype': e.field.c_type,
                'line_no': ln,
            })
    return summary


# ============================================================
# 行号定位
# ============================================================
def _build_line_index(original_lines):
    """构建 {(字段名, 注释地址) → 行号} 和 {字段名 → [行号]} 映射，
    用原始行（未预处理）匹配实际文件行号。引入注释地址解决同名字段的行号歧义。"""
    idx = {}           # (name, comment_addr) -> line_no
    name_to_lines = {} # name -> [line_no]
    for line_no, line in enumerate(original_lines, start=1):
        stripped = re.sub(r'//[^\n]*', '', line).strip()
        if not stripped or stripped.startswith('#') or stripped.startswith('//'):
            continue
        _, comment = extract_comment(line)
        ai = parse_addr(comment)
        comment_addr = ai[0] if ai[0] is not None and ai[0] >= 100 else None
        fl = parse_field_decl(stripped)
        for _, names in fl:
            for nm, _, _ in names:
                if nm:
                    key = (nm, comment_addr)
                    if key not in idx:
                        idx[key] = line_no
                    if nm not in name_to_lines:
                        name_to_lines[nm] = []
                    if line_no not in name_to_lines[nm]:
                        name_to_lines[nm].append(line_no)
    return idx, name_to_lines


def annotate_line_numbers(entries, header_path):
    """为校验条目标注头文件行号，返回 {entry_index: line_no}。
    同名不同地址的字段通过注释地址精确区分。"""
    result = {}
    try:
        raw = read_header_file(header_path)
        lines = raw.split('\n')
        line_idx, name_to_lines = _build_line_index(lines)
        for i, e in enumerate(entries):
            name = e.field.name
            short = name.rsplit('.', 1)[-1] if '.' in name else name
            short = re.sub(r'\[\d+\]$', '', short)
            comment_addr = e.field.comment_addr

            # 优先用 (短名, 注释地址) 精确匹配
            key = (short, comment_addr)
            if key in line_idx:
                result[i] = line_idx[key]
            elif short in name_to_lines and len(name_to_lines[short]) == 1:
                # 唯一名字 → 安全使用
                result[i] = name_to_lines[short][0]
            elif '_' in short and re.match(r'.*_\d+$', short):
                base = re.sub(r'_\d+$', '', short)
                base_key = (base, comment_addr)
                if base_key in line_idx:
                    result[i] = line_idx[base_key]
                elif base in name_to_lines and len(name_to_lines[base]) == 1:
                    result[i] = name_to_lines[base][0]
    except Exception:
        pass
    return result


# ============================================================
# 生成与合并
# ============================================================
def generate_rows(entries):
    """将校验通过的entries转换为CsvRow列表，去重"""
    rows = []
    seen = set()
    for e in entries:
        addr = e.final_addr
        if addr is None:
            continue
        # 若用户选择了与计算不同的地址，更新field
        if e.user_choice is not None and isinstance(e.user_choice, int) and e.user_choice != e.field.register_addr:
            e.field.register_addr = e.user_choice
            # 同时更新位变量的地址
            pass

        fi = e.field
        # 位域结构体的"父条目"只用于冲突检测，不能生成独立CSV行
        if getattr(fi, 'is_bitfield_parent', False):
            continue
        # 确定实际寄存器地址
        actual_addr = e.final_addr
        if actual_addr is None:
            continue

        # 生成key去重 (非位域字段可能由于用户选择产生重叠)
        bit_key = fi.bit_index
        key = (actual_addr, bit_key)
        if key in seen:
            continue
        seen.add(key)

        # 临时覆盖地址以生成row
        saved_addr = fi.register_addr
        fi.register_addr = actual_addr
        row = _make_csv_row(fi, 0)  # idx later
        fi.register_addr = saved_addr
        rows.append(row)

    # 重新编号
    for i, r in enumerate(rows):
        r.idx = i
    return rows


def merge_with_template(template_rows, template_order, gen_rows):
    """
    在模板基础上合并生成的新条目：
    - 模板有+程序有 → 核对，类型不对则修正
    - 模板有+程序无 → 保留
    - 程序有+模板无 → 补充
    返回 (result, stats, details, warnings)
    """
    gen_map = {}
    for r in gen_rows:
        gen_map[r.key] = r

    # 构建冲突地址集：模板有SINGLE条目 + gen有位变量子条目 → 冲突
    template_single_addrs = {k[0] for k in template_rows if k[1] is None}
    gen_bit_addrs = {k[0] for k in gen_map if k[1] is not None}
    conflict_addrs = template_single_addrs & gen_bit_addrs

    used_gen = set()
    result = []
    stats = {'kept': 0, 'corrected': 0, 'added': 0, 'preserved': 0}
    details = {'added': [], 'corrected': []}
    warnings = []

    # 统计冲突地址跳过的位变量
    skipped_bit_vars = {}  # addr -> list of vnames

    for key, sub_idx in template_order:
        row_list = template_rows.get(key, [])
        exist_row = row_list[sub_idx] if sub_idx < len(row_list) else None

        if key in gen_map:
            gen_row = gen_map[key]
            if exist_row and _needs_correction(exist_row, gen_row):
                corrected = _correct_row(exist_row, gen_row, len(result))
                result.append(corrected)
                stats['corrected'] += 1
                # 记录修正详情（仅记录实际变化项）
                exist_list = exist_row if isinstance(exist_row, list) else exist_row.to_list()
                gen_list = gen_row.to_list()
                old_vtype = exist_list[2] if len(exist_list) > 2 else '?'
                new_vtype = gen_list[2]
                old_ch = (exist_list[3][2:] if len(exist_list) > 3 and exist_list[3][:2] in ('只读', '读写') else exist_list[3]) if len(exist_list) > 3 else '?'
                new_ch = gen_row.ch_name
                old_dt = exist_list[6] if len(exist_list) > 6 else '?'
                new_dt = gen_list[6]
                old_addr = exist_list[7] if len(exist_list) > 7 else '?'
                new_addr = gen_list[7]
                changes = []
                if old_vtype != new_vtype:
                    changes.append(f'{old_vtype}→{new_vtype}')
                if old_dt != new_dt:
                    changes.append(f'{old_dt}→{new_dt}')
                if old_ch != new_ch:
                    changes.append(f'{old_ch}→{new_ch}')
                if old_addr != new_addr:
                    changes.append(f'addr {old_addr}→{new_addr}')
                details['corrected'].append({
                    'addr': gen_row.reg_addr,
                    'vname': corrected.vname,
                    'vtype': corrected.vtype,
                    'ch_name': corrected.ch_name,
                    'old_vtype': old_vtype,
                    'old_ch_name': old_ch,
                    'changes': '; '.join(changes) if changes else '(vname only)',
                })
                # Bug 2: 检测通道类型不匹配
                mismatch = _ch_name_type_mismatch(exist_row, gen_row)
                if mismatch:
                    t_ch, g_ch = mismatch
                    warnings.append({
                        'type': 'type_mismatch',
                        'addr': gen_row.reg_addr,
                        'vname': corrected.vname,
                        'message': f'通道类型不一致：模板={t_ch}，头文件={g_ch}，已按头文件修正（导入MCGS后请确认变量名未被清空）',
                    })
            elif exist_row:
                result.append(_existing_to_csvrow(exist_row, len(result)))
                stats['kept'] += 1
                # Bug 2: 保留的条目也检测通道类型不匹配
                mismatch = _ch_name_type_mismatch(exist_row, gen_row)
                if mismatch:
                    t_ch, g_ch = mismatch
                    warnings.append({
                        'type': 'type_mismatch',
                        'addr': gen_row.reg_addr,
                        'vname': gen_row.vname,
                        'message': f'通道类型不一致：模板={t_ch}，头文件={g_ch}，保留模板类型',
                    })
            else:
                result.append(gen_row)
                stats['added'] += 1
                details['added'].append({
                    'addr': gen_row.reg_addr,
                    'vname': gen_row.vname,
                    'vtype': gen_row.vtype,
                    'ch_name': gen_row.ch_name,
                })
            used_gen.add(key)
        else:
            if exist_row:
                result.append(_existing_to_csvrow(exist_row, len(result)))
                stats['preserved'] += 1

    # 补充程序有模板无的
    # 标量只和模板里的标量比较；同一地址可能已有位变量（如 D1506_0），
    # 这时仍应补充标量 D1506，不能按"地址已存在"跳过。
    existing_scalar_addrs = {k[0] for k in template_rows if k[1] is None}
    for r in gen_rows:
        gkey = r.key
        if gkey not in used_gen:
            base_addr = gkey[0]
            gen_bit = gkey[1]
            # Bug 1: 模板已有SINGLE，跳过同址的位变量子条目
            if gen_bit is not None and base_addr in conflict_addrs:
                if base_addr not in skipped_bit_vars:
                    skipped_bit_vars[base_addr] = []
                skipped_bit_vars[base_addr].append(r.vname)
                continue
            if gen_bit is None and base_addr in existing_scalar_addrs:
                continue
            result.append(r)
            stats['added'] += 1
            details['added'].append({
                'addr': r.reg_addr,
                'vname': r.vname,
                'vtype': r.vtype,
                'ch_name': r.ch_name,
            })

    # Bug 1 警告：汇总同址跳过的位变量
    for addr, names in sorted(skipped_bit_vars.items()):
        # 找到模板中该地址的SINGLE条目名称
        tpl_vname = ''
        for r in result:
            if r.reg_addr == str(addr) and r.vtype != 'INTEGER':
                tpl_vname = r.vname
                break
        warnings.append({
            'type': 'bitfield_skip',
            'addr': addr,
            'vname': tpl_vname or f'D{addr}',
            'message': f'模板已有{tpl_vname or f"D{addr}"}(SINGLE)，跳过位变量{",".join(names[:5])}{"..." if len(names) > 5 else ""}(共{len(names)}个)',
            'skipped_count': len(names),
            'skipped': names,
        })

    for i, r in enumerate(result):
        r.idx = i
    return result, stats, details, warnings


def _needs_correction(exist_row, gen_row):
    exist_list = exist_row if isinstance(exist_row, list) else exist_row.to_list()
    gen_list = gen_row.to_list()
    checks = [
        ('变量类型', exist_list[2] if len(exist_list) > 2 else '', gen_list[2]),
        ('寄存器地址', exist_list[7] if len(exist_list) > 7 else '', gen_list[7]),
        ('MCGS数据类型', exist_list[6] if len(exist_list) > 6 else '', gen_list[6]),
    ]
    for _, ev, gv in checks:
        if ev != gv:
            return True
    # 通道名称里的类型前缀（4DF/4DUB/4WUB/4DB...）也必须一致
    if _ch_name_type_mismatch(exist_row, gen_row):
        return True
    return False


def _ch_name_type_mismatch(exist_row, gen_row):
    """检测模板与头文件的通道类型前缀是否不一致。
    返回 (template_ch, gen_ch) 元组，一致则返回 None。"""
    exist_list = exist_row if isinstance(exist_row, list) else exist_row.to_list()
    gen_list = gen_row.to_list()
    exist_ch = exist_list[3] if len(exist_list) > 3 else ''
    gen_ch = gen_list[3]
    exist_type = exist_ch[2:] if exist_ch[:2] in ('只读', '读写') else exist_ch
    gen_type = gen_ch[2:] if gen_ch[:2] in ('只读', '读写') else gen_ch
    if exist_type != gen_type:
        return (exist_type, gen_type)
    return None


def _correct_row(exist_row, gen_row, new_idx):
    exist_list = exist_row if isinstance(exist_row, list) else exist_row.to_list()
    gen_list = gen_row.to_list()
    exist_rw = exist_list[4] if len(exist_list) > 4 else gen_list[4]
    exist_offset = exist_list[8] if len(exist_list) > 8 else ''
    exist_freq = exist_list[9] if len(exist_list) > 9 else ''
    exist_wait = exist_list[10] if len(exist_list) > 10 else ''
    gen_comment = gen_list[6]
    exist_vname = exist_list[1] if len(exist_list) > 1 else gen_list[1]
    if re.match(r'^D\d', exist_vname):
        exist_vname = gen_list[1]
    # 通道类型一致时保留模板通道名，避免 MCGS 导入时清空变量名；
    # 通道类型不一致时必须改用头文件的前缀，否则"通道名称"和"数据类型"两列矛盾。
    exist_ch_full = exist_list[3] if len(exist_list) > 3 else ''
    template_ch = exist_ch_full
    for prefix in ('只读', '读写'):
        if exist_ch_full.startswith(prefix):
            template_ch = exist_ch_full[len(prefix):]
            break
    if _ch_name_type_mismatch(exist_row, gen_row):
        out_ch_name = gen_row.ch_name
    else:
        out_ch_name = template_ch if template_ch else gen_row.ch_name
    # 该列实际是MCGS数据类型（32位 浮点数/16位 无符号二进制...），
    # 修正时必须用头文件算出的类型，不能沿用模板旧类型。
    out_comment = gen_comment
    return CsvRow(
        idx=new_idx, vname=exist_vname, vtype=gen_list[2],
        ch_name=out_ch_name, rw=exist_rw,
        reg_area=gen_list[5],
        comment=out_comment,
        reg_addr=gen_list[7],
        reg_offset=exist_offset if exist_offset else (gen_list[8] if len(gen_list) > 8 else ''),
        freq=exist_freq if exist_freq else (gen_list[9] if len(gen_list) > 9 else '1'),
        wait_time=exist_wait if exist_wait else (gen_list[10] if len(gen_list) > 10 else ''),
    )


def _existing_to_csvrow(exist_row, idx):
    while len(exist_row) < 11:
        exist_row.append('')
    ch_full = exist_row[3] if len(exist_row) > 3 else ''
    rw = exist_row[4] if len(exist_row) > 4 else '读写'
    ch_name = ch_full
    for prefix in ('只读', '读写'):
        if ch_full.startswith(prefix):
            ch_name = ch_full[len(prefix):]
            break
    return CsvRow(
        idx=idx, vname=exist_row[1],
        vtype=exist_row[2] if exist_row[2] else 'SINGLE',
        ch_name=ch_name, rw=rw,
        reg_area=exist_row[5] if len(exist_row) > 5 else '[4区]输出寄存器',
        comment=exist_row[6] if len(exist_row) > 6 else '',
        reg_addr=exist_row[7] if len(exist_row) > 7 else '',
        reg_offset=exist_row[8] if len(exist_row) > 8 else '',
        freq=exist_row[9] if len(exist_row) > 9 else '1',
        wait_time=exist_row[10] if len(exist_row) > 10 else '',
    )


# ============================================================
# 查找头文件
# ============================================================
def find_header(proj_dir):
    # 常见路径 + 常见大小写变体
    for name in ['DataDefine.h', 'datadefine.h', 'DATADEFINE.H', 'Datadefine.h',
                 'dataDefine.h', 'DataDefine.H']:
        for sub in ['Code/APP/', 'Code/App/', 'Code/APP/App.User/',
                    'Code/App/App.User/', '']:
            p = os.path.join(proj_dir, sub, name)
            if os.path.exists(p):
                return p
    # 递归兜底：不区分大小写
    for root, dirs, files in os.walk(proj_dir):
        for f in files:
            if f.lower() == 'datadefine.h':
                return os.path.join(root, f)
    return None


# ============================================================
# CLI 主入口
# ============================================================
def _print_detect_report(all_fields, entries, range_violations,
                         conflict_cnt, unverified_cnt, line_map,
                         user_bodies, macros, hp):
    """检测模式：输出地址检测报告"""
    verified_cnt = len(entries) - conflict_cnt - unverified_cnt

    print()
    print('=' * 70)
    print('  DataDefine.h 地址检测报告')
    print('=' * 70)
    print(f'  头文件: {hp}')

    # 分区信息
    section_info = []
    for tag, (body, base) in user_bodies.items():
        if tag == 'GUR':
            lo, hi = base, base + macros.get('USERREADLEN', 1000) // 2 - 1
        elif tag == 'GUW':
            lo, hi = base, base + macros.get('USERWRITELEN', 1000) // 2 - 1
        else:
            lo, hi = base, base + macros.get('USERSAVELEN', 4000) // 2 - 1
        cnt = sum(1 for fi in all_fields if fi.section == tag and fi.bit_index is None)
        section_info.append(f'{tag}[{lo}-{hi}]({cnt}字段)')
    section_str = ' | '.join(section_info)
    print(f'  分区: {section_str}')
    print(f'  字段总数: {len(all_fields)}')
    print(f'  地址校验: {verified_cnt} 一致, {conflict_cnt} 冲突, {unverified_cnt} 无注释')

    # 越界警告
    if range_violations:
        print(f'\n  {"─" * 60}')
        print(f'  越界地址警告 ({len(range_violations)} 处):')
        for fi, addr, rng, src in range_violations[:30]:
            print(f'    [{fi.section}] {fi.name} — {src}地址 {addr} 超出范围 {rng}')
        if len(range_violations) > 30:
            print(f'    ... 还有 {len(range_violations) - 30} 处')

    # 冲突和无注释明细
    if conflict_cnt > 0 or unverified_cnt > 0:
        summary = get_conflict_summary(entries, line_map)
        if summary:
            conflicts = [s for s in summary if s['status'] == 'conflict']
            unverified = [s for s in summary if s['status'] == 'unverified']

            if conflicts:
                print('\n  ' + '─' * 60)
                print(f'  地址冲突 ({len(conflicts)} 项):')
                print('  {:<5} {:<40} {:<5} {:<8} {:<8}'.format('行号', '字段名', '分区', '计算值', '注释值'))
                for s in conflicts[:50]:
                    ln = str(s.get('line_no', ''))
                    cmt = str(s['comment']) if s['comment'] else '--'
                    name = s['name']; section = s['section']; calc = s['calc']
                    print(f'  {ln:<5} {name:<40} {section:<5} {calc:<8} {cmt:<8}')
                if len(conflicts) > 50:
                    print(f'  ... 还有 {len(conflicts) - 50} 项')

            if unverified:
                print('\n  ' + '─' * 60)
                print(f'  无注释字段 ({len(unverified)} 项):')
                print('  {:<5} {:<40} {:<5} {:<8}'.format('行号', '字段名', '分区', '计算值'))
                for s in unverified[:50]:
                    ln = str(s.get('line_no', ''))
                    name = s['name']; section = s['section']; calc = s['calc']
                    print(f'  {ln:<5} {name:<40} {section:<5} {calc:<8}')
                if len(unverified) > 50:
                    print(f'  ... 还有 {len(unverified) - 50} 项')

    # 各区字段明细
    print('\n  ' + '-' * 60)
    print('  各分区字段明细:')
    for tag in ['GUR', 'GUW', 'GUS']:
        if tag in user_bodies:
            flds = [fi for fi in all_fields if fi.section == tag]
            print(f'\n  [{tag}] ({len(flds)} 个字段)')
            print('  {:<6} {:<45} {:<8} {}'.format('地址', '字段名', 'C类型', '注释'))
            for fi in flds[:80]:
                addr = f'D{fi.register_addr}'
                if fi.bit_index is not None:
                    addr += f'_{fi.bit_index}'
                cmt = fi.comment[:40] if fi.comment else ''
                print(f'  {addr:<6} {fi.name:<45} {fi.c_type:<8} {cmt}')
            if len(flds) > 80:
                print(f'  ... 还有 {len(flds) - 80} 个字段（已省略，含位域子条目）')

    print()
    print('=' * 70)
    print('  检测完成')
    print('=' * 70)


def main():
    parser = argparse.ArgumentParser(
        description='Modbus RTU CSV 更新工具 - 基于模板更新地址映射表（仅处理GUR/GUW/GUS用户分区）',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python export_modbus_csv.py . -i 模板.csv
  python export_modbus_csv.py . -i 模板.csv -o 新表.csv
  python export_modbus_csv.py . -i 模板.csv --auto-calc

说明:
  模板CSV (-i) 为必填参数。
  仅处理 DataDefine.h 中 GUR/GUW/GUS 三个用户分区。
  模板中已有的Sys区条目和自定义条目保持不变。
        """)
    parser.add_argument('proj_dir', nargs='?', default='.',
                        help='工程目录路径 (默认当前目录)')
    parser.add_argument('--input', '-i', required=False, default=None,
                        help='模板CSV文件路径（生成模式必填）')
    parser.add_argument('--output', '-o', default=None,
                        help='输出CSV文件路径 (默认: 工程目录下 ModbusRTU_地址从0开始_串口.csv)')
    parser.add_argument('--auto-calc', action='store_true',
                        help='冲突时自动使用计算值，跳过交互')
    parser.add_argument('--detect', '-d', action='store_true',
                        help='检测模式：仅分析DataDefine.h并输出检测报告，无需模板CSV，不生成输出文件')
    parser.add_argument('--encoding', '-e', default='gb18030',
                        help='输出CSV编码 (默认: gb18030)')
    args = parser.parse_args()

    proj = args.proj_dir
    if not os.path.isdir(proj):
        print(f'错误: 工程目录不存在: {proj}')
        sys.exit(1)

    # 找头文件
    hp = find_header(proj)
    if not hp:
        print(f'错误: 在 {proj} 中找不到 DataDefine.h')
        sys.exit(1)

    detect_mode = args.detect

    if not detect_mode and not args.input:
        print('错误: 生成模式需要模板CSV (-i)，或使用 --detect 进入检测模式')
        sys.exit(1)

    if detect_mode:
        print(f'工程目录: {proj}')
        print(f'头文件: {hp}')
        print(f'模式: 检测模式（仅分析，不生成CSV）')
        print()
    else:
        # 确定输出路径
        if args.output:
            out_path = args.output
        else:
            out_path = os.path.join(proj, 'ModbusRTU_地址从0开始_串口.csv')

        # 安全检查: 输入输出同文件自动另存
        template_path = args.input
        if os.path.abspath(template_path) == os.path.abspath(out_path):
            base, ext = os.path.splitext(out_path)
            out_path = f'{base}_updated{ext}'
            print(f'注意: 输入=输出同一文件，自动另存为 → {os.path.basename(out_path)}')

        print(f'工程目录: {proj}')
        print(f'头文件: {hp}')
        print(f'模板CSV: {template_path}')
        print(f'输出: {out_path}')
        print()

    # 解析头文件
    print('解析头文件...')
    raw_text = read_header_file(hp)
    lines = preprocess_lines(raw_text)
    macros = extract_macros(lines)
    typedefs = parse_typedefs(lines)

    # 找到三个User struct体
    user_bodies = find_user_struct_bodies(lines, macros)
    if not user_bodies:
        print('错误: 找不到任何User.Data分区 (GUR/GUW/GUS)')
        sys.exit(1)

    # 收集所有字段
    all_fields = []
    for tag, (body, base) in user_bodies.items():
        if tag == 'GUR':
            rw = '只读'
        elif tag == 'GUW':
            rw = '读写'
        else:
            rw = '读写'

        print(f'  遍历 {tag} (base={base})...')
        for fi in _traverse_struct_body(body, base, typedefs, macros, rw, tag):
            all_fields.append(fi)

    print(f'  收集到 {len(all_fields)} 个字段')

    # 地址校验
    entries, conflict_cnt, unverified_cnt = verify_fields(all_fields, args.auto_calc)

    # 行号定位
    line_map = annotate_line_numbers(entries, hp)

    # 越界检查
    section_bases = {tag: base for tag, (body, base) in user_bodies.items()}
    range_violations = check_range_violations(all_fields, section_bases, macros)
    if range_violations:
        print(f'\n  ⚠ 越界地址警告 ({len(range_violations)} 处):')
        for fi, addr, rng, src in range_violations[:20]:
            print(f'  {src}地址 {addr} 超出 {fi.section} 范围 {rng}: {fi.name}')
        if len(range_violations) > 20:
            print(f'  ... 还有 {len(range_violations)-20} 处')
    print(f'  地址校验: {len(entries) - conflict_cnt - unverified_cnt} 一致, '
          f'{conflict_cnt} 冲突, {unverified_cnt} 无注释')

    # 检测模式：输出报告后退出（在冲突审核之前，只读展示）
    if detect_mode:
        # 用 auto_calc 行为填充 choices，确保统计正确
        for e in entries:
            if e.status != 'verified':
                e.user_choice = e.calc_addr
        _print_detect_report(all_fields, entries, range_violations,
                             conflict_cnt, unverified_cnt, line_map,
                             user_bodies, macros, hp)
        return

    # 处理冲突/无注释
    if conflict_cnt > 0 or unverified_cnt > 0:
        if args.auto_calc:
            print('  --auto-calc: 自动使用计算值')
            for e in entries:
                if e.status != 'verified':
                    e.user_choice = e.calc_addr
        else:
            # CLI交互模式
            print()
            summary = get_conflict_summary(entries, line_map)
            if summary:
                print('=' * 80)
                print(f'地址校验: {conflict_cnt} 冲突, {unverified_cnt} 无注释')
                print('=' * 80)
                print(f'{"#":>3} {"行号":>5} {"字段名":<35} {"分区":<5} {"计算值":>6} {"注释值":>8} {"状态":<10}')
                print('-' * 80)
                for i, s in enumerate(summary):
                    cmt = str(s['comment']) if s['comment'] else '--'
                    st = '冲突' if s['status'] == 'conflict' else '无注释'
                    ln = str(s.get('line_no', ''))
                    print(f'{i+1:>3} {ln:>5} {s["name"]:<35} {s["section"]:<5} {s["calc"]:>6} {cmt:>8} {st:<10}')
                print('-' * 80)
                print()
                print('处理方式:')
                print('  [c] 全部使用计算值 (默认)')
                print('  [n] 全部使用注释值 (冲突项) / 计算值 (无注释项)')
                print('  [s] 逐项选择')
                print('  [q] 退出')
                choice = input('请选择 [c/n/s/q]: ').strip().lower()

                if choice == 'q':
                    print('已取消')
                    sys.exit(0)
                elif choice == 'n':
                    for e in entries:
                        if e.status == 'conflict' and e.comment_addr is not None:
                            e.user_choice = e.comment_addr
                        elif e.status == 'unverified':
                            e.user_choice = e.calc_addr
                elif choice == 's':
                    for i, s in enumerate(summary):
                        entry = [e for e in entries if e.status in ('conflict', 'unverified')
                                 and e.field.name == s['name'] and e.field.section == s['section']]
                        if entry:
                            e = entry[0]
                            cmt_str = str(s['comment']) if s['comment'] else '无'
                            sc = input(f'  [{i+1}/{len(summary)}] {s["name"]} (算={s["calc"]}, 注={cmt_str}) '
                                       f'[c=计算/n=注释/s=跳过]: ').strip().lower()
                            if sc == 'n' and e.comment_addr is not None:
                                e.user_choice = e.comment_addr
                            elif sc == 's':
                                e.user_choice = 'skip'
                            else:
                                e.user_choice = e.calc_addr
                else:
                    # 默认: 全部使用计算值
                    for e in entries:
                        if e.status != 'verified':
                            e.user_choice = e.calc_addr

    # 生成CSV行
    gen_rows = generate_rows(entries)
    print(f'  生成 {len(gen_rows)} 个CSV条目')

    # 读取模板
    print(f'读取模板CSV...')
    existing_rows, existing_order, _ = read_existing_csv(template_path)
    print(f'  模板有 {len(existing_order)} 个条目')

    # 合并
    final_rows, stats, details, warnings = merge_with_template(existing_rows, existing_order, gen_rows)
    print(f'  合并结果: 保留{stats["kept"]} + 修正{stats["corrected"]} '
          f'+ 新增{stats["added"]} + 自定义{stats["preserved"]}')
    print(f'  最终条目数: {len(final_rows)}')

    # 显示补充明细
    if details['added']:
        print(f'\n  补充条目 ({len(details["added"])} 项):')
        print(f'  {"地址":>6}  {"变量名":<12} {"类型":<8} {"通道名称":<16}')
        print(f'  {"-"*46}')
        for d in details['added'][:50]:
            print(f'  {d["addr"]:>6}  {d["vname"]:<12} {d["vtype"]:<8} {d["ch_name"]:<16}')
        if len(details['added']) > 50:
            print(f'  ... 还有 {len(details["added"]) - 50} 项')

    # 显示修正明细
    if details['corrected']:
        print(f'\n  修正条目 ({len(details["corrected"])} 项):')
        print(f'  {"地址":>6}  {"变量名":<12} {"类型":<16} {"通道名":<20}')
        print(f'  {"-"*58}')
        for d in details['corrected'][:30]:
            print(f'  {d["addr"]:>6}  {d["vname"]:<12} '
                  f'{d["old_vtype"]}→{d["vtype"]:<8} '
                  f'{d["old_ch_name"]}→{d["ch_name"]}')
        if len(details['corrected']) > 30:
            print(f'  ... 还有 {len(details["corrected"]) - 30} 项')

    # 显示警告
    if warnings:
        print(f'\n  ⚠ 警告 ({len(warnings)} 项):')
        bitfield_warns = [w for w in warnings if w['type'] == 'bitfield_skip']
        type_warns = [w for w in warnings if w['type'] == 'type_mismatch']
        if bitfield_warns:
            print(f'  --- 位域冲突 ({len(bitfield_warns)} 处，已保留模板SINGLE，跳过位变量) ---')
            for w in bitfield_warns:
                print(f'  {w["message"]}')
        if type_warns:
            print(f'  --- 通道类型不一致 ({len(type_warns)} 处，已保留模板类型) ---')
            for w in type_warns[:20]:
                print(f'  [{w["vname"]}] {w["message"]}')
            if len(type_warns) > 20:
                print(f'  ... 还有 {len(type_warns) - 20} 项')

    # 写入
    write_csv_smart(final_rows, out_path, args.encoding, template_path=template_path)
    print(f'\n[完成] 已导出 → {out_path}')


if __name__ == '__main__':
    main()
