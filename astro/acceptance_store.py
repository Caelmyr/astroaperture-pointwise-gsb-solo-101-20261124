"""双针孔验收单的修订式本地存储与测量编排。

一张验收单对应同一教具、同一曝光增益的一组原证。原片 16 位光栅逐张原样
落盘（只封不拆的那张永远不会被分照顶替），孔径几何与随片工卡角色写入
``sheet.json``；每次重开都用原孔径工具重新扣天空、重新联立，保证角色、
原候选与回片结果可复核。
"""

import json
from hashlib import sha256
from pathlib import Path
from shutil import rmtree
from threading import RLock
from uuid import uuid4

from werkzeug.exceptions import NotFound

from image_lab.validation import Conflict, Invalid, choice, integer, number, object_value, text, timestamp
from . import acceptance, photometry, raster

# 验收单允许的原证角色。
ROLES = ('open', 'mask_a', 'mask_b', 'separated_a', 'separated_b')
MIXED_ROLES = ('open', 'mask_a', 'mask_b')
SEPARATED_ROLES = ('separated_a', 'separated_b')
ROLE_LABELS = {
    'open': '开口照（A+B）',
    'mask_a': 'A 口挡片照（本星 A，邻光 B 漏一次）',
    'mask_b': 'B 口挡片照（本星 B，邻光 A 折返漏两次）',
    'separated_a': '开封分照 · A',
    'separated_b': '开封分照 · B',
}


def _read(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        raise NotFound('找不到这份验收单。') from None


def _write(path, value):
    pending = path.with_name('.' + path.name + '-' + uuid4().hex)
    try:
        pending.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding='utf-8')
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def geometry(value, size):
    """校验混合照共用的孔径几何（与原孔径测光同一套参数约束）。"""
    value = object_value(value, '孔径几何')
    x = number(value.get('x'), '孔径中心 X', 0, size[0] - 1)
    y = number(value.get('y'), '孔径中心 Y', 0, size[1] - 1)
    radius = number(value.get('radius'), '孔径半径', 2, 45)
    inner = number(value.get('inner'), '天空环内半径', 3, 85)
    outer = number(value.get('outer'), '天空环外半径', 5, 110)
    if inner < radius + 1 or outer < inner + 2:
        raise Invalid('天空环内边须离孔径至少 1 像素，环宽至少 2 像素。')
    return {'x': x, 'y': y, 'radius': radius, 'inner': inner, 'outer': outer}


class AcceptanceStore:
    def __init__(self, root):
        self.root = Path(root) / 'acceptance'
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()

    def directory(self, key):
        if not isinstance(key, str) or len(key) != 32 or any(c not in '0123456789abcdef' for c in key):
            raise Invalid('验收单编号无效。')
        return self.root / key

    def open(self, key):
        return _read(self.directory(key) / 'sheet.json')

    def list(self):
        records = (_read(path) for path in self.root.glob('[0-9a-f]*/sheet.json'))
        summary = [{name: record[name] for name in
                    ('id', 'name', 'created', 'revision', 'fixture_state', 'status')}
                   for record in records]
        return sorted(summary, key=lambda item: item['created'], reverse=True)

    def create(self, name, field, geom, gain, filename=None, synthetic=False):
        title = text(name, '验收单名称', 84, False)
        gain = text(gain, '曝光增益标识', 60, False)
        size = [int(field.shape[1]), int(field.shape[0])]
        aperture = geometry(geom, size)
        key = uuid4().hex
        raw = raster.png(field)
        state = {
            'id': key, 'name': title, 'created': timestamp(), 'revision': 1,
            'gain': gain, 'size': size, 'aperture': aperture,
            'fixture_state': 'sealed', 'opened_at': None, 'synthetic': synthetic,
            'source_name': filename, 'photos': [], 'analysis': None, 'verdict': None,
        }
        directory = self.root / ('.' + key)
        directory.mkdir()
        try:
            (directory / 'photos').mkdir()
            (directory / 'photos' / 'open.png').write_bytes(raw)
            state['photos'].append(self._photo_record('open', raw, field, aperture))
            state = self._recompute(state)
            _write(directory / 'sheet.json', state)
            directory.rename(self.directory(key))
        finally:
            if directory.exists():
                rmtree(directory)
        return self.open(key)

    def _photo_record(self, role, raw, field, aperture):
        star = {'id': role, **aperture}
        facts = photometry.measure(field, star, [])
        scalar_names = ('net', 'sky', 'sky_scatter', 'sky_error', 'sum', 'source_pixels',
                        'sky_pixels', 'peak', 'saturated', 'usable')
        measurement = {}
        for name in scalar_names:
            value = facts[name]
            measurement[name] = value.item() if hasattr(value, 'item') else value
        measurement['reason'] = facts['reason']
        return {
            'role': role, 'label': ROLE_LABELS[role],
            'source_sha256': sha256(raw).hexdigest(),
            'aperture': aperture, 'measurement': measurement,
        }

    def current(self, key, revision):
        record = self.open(key)
        if integer(revision, '修订号', 1) != record['revision']:
            raise Conflict('该验收单已经改变，请刷新后重试。')
        return record

    def raster(self, key, role):
        record = self.open(key)
        if not any(photo['role'] == role for photo in record['photos']):
            raise NotFound('验收单里没有这张原证。')
        return raster.read(self.directory(key) / 'photos' / f'{role}.png')

    def add_photo(self, key, revision, role, field, card_gain, center=None):
        role = choice(role, '原证角色', list(ROLES))
        with self.lock:
            record = self.current(key, revision)
            if any(photo['role'] == role for photo in record['photos']):
                raise Invalid(f'{ROLE_LABELS[role]}已经在单，原片保留，不允许顶替。')
            if text(card_gain, '随片工卡增益', 60, False) != record['gain']:
                raise Invalid('随片工卡的曝光增益与本验收单不一致，不能并入同一教具单据。')
            if list(field.shape[::-1]) != record['size']:
                raise Invalid('画幅尺寸须与开口照一致，保证同一孔径几何。')
            if role in MIXED_ROLES:
                if record['fixture_state'] != 'sealed':
                    raise Invalid('夹具已开封，不能再补封片照；开封只收独立分照。')
                aperture = dict(record['aperture'])
            else:
                if record['fixture_state'] != 'opened':
                    raise Invalid('还未登记实际开封，不能收入开封分照；打算开封不等于已经开封。')
                aperture = self._separated_aperture(record, role, center)
            raw = raster.png(field)
            (self.directory(key) / 'photos' / f'{role}.png').write_bytes(raw)
            record['photos'].append(self._photo_record(role, raw, field, aperture))
            record['revision'] += 1
            record = self._recompute(record)
            _write(self.directory(key) / 'sheet.json', record)
            return record

    def _separated_aperture(self, record, role, center):
        # 分照沿用同一孔径半径与天空环宽度，中心按随片工卡对各自针孔。
        base = record['aperture']
        point = object_value(center or {}, '分照孔径中心')
        aperture = {
            'x': number(point.get('x'), '孔径中心 X', 0, record['size'][0] - 1),
            'y': number(point.get('y'), '孔径中心 Y', 0, record['size'][1] - 1),
            'radius': base['radius'], 'inner': base['inner'], 'outer': base['outer'],
        }
        star_key = role[-1]
        record.setdefault('separated_apertures', {})[star_key] = aperture
        return aperture

    def mark_opened(self, key, revision):
        """登记本班实际开封；动作不可逆，且不能拿未开封状态冒充。"""
        with self.lock:
            record = self.current(key, revision)
            if record['fixture_state'] == 'opened':
                raise Invalid('该教具已登记开封。')
            record['fixture_state'] = 'opened'
            record['opened_at'] = timestamp()
            record['revision'] += 1
            _write(self.directory(key) / 'sheet.json', record)
            return record

    def _recompute(self, record):
        """用原孔径读数重新联立全部在拍原证，并（若已开封）核验分照。"""
        readings = []
        for photo in record['photos']:
            if photo['role'] not in MIXED_ROLES:
                continue
            facts = photo['measurement']
            if not facts['usable'] or facts['net'] <= 0 or not facts['sky_error']:
                continue
            readings.append({'role': photo['role'], 'net': facts['net'],
                             'sigma': facts['sky_error'], 'photo_id': photo['role']})
        record['analysis'] = acceptance.analyze(readings)
        record['status'] = record['analysis']['status']
        separated = {}
        for photo in record['photos']:
            if photo['role'] not in SEPARATED_ROLES:
                continue
            facts = photo['measurement']
            if facts['usable'] and facts['net'] > 0 and facts['sky_error']:
                star_key = photo['role'].split('_')[1].upper()
                separated[star_key] = {'net': facts['net'], 'sigma': facts['sky_error']}
        if record['fixture_state'] == 'opened' and separated:
            record['verdict'] = acceptance.verify_opened(record['analysis'], separated)
        else:
            record['verdict'] = None
        return record

    def refresh(self, key):
        """重开验收单：基于落盘原片重新测量、重新联立，结果可复核。"""
        with self.lock:
            record = self.open(key)
            record = self._recompute(record)
            _write(self.directory(key) / 'sheet.json', record)
            return record
