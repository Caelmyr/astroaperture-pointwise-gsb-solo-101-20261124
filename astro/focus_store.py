"""五针孔焦调观测的本地持久化：两张原片、标定分析、采用设置与回片记录。"""

import json
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from threading import RLock
from uuid import uuid4

from werkzeug.exceptions import NotFound

from image_lab.validation import timestamp

from . import focus, raster


def _read_json(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        raise NotFound('找不到这份焦调观测。') from None


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name('.' + path.name + '-' + uuid4().hex)
    try:
        pending.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
                           encoding='utf-8')
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def _png_bytes(field):
    return raster.png(field)


def _sha(data):
    return sha256(data).hexdigest()


class FocusStore:
    def __init__(self, root):
        self.root = Path(root) / 'focus'
        self.sessions_dir = self.root / 'sessions'
        self.orders_dir = self.root / 'orders'
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.orders_dir.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()

    # ------------------------------------------------------------ 标定草稿

    def create_session(self, name, frame_a, frame_b, axis_a=0.0, axis_b=4.0,
                       source_a=None, source_b=None, synthetic=False):
        with self.lock:
            sid = uuid4().hex
            directory = self.sessions_dir / sid
            frames_dir = directory / 'frames'
            frames_dir.mkdir(parents=True)
            data_a = _png_bytes(frame_a)
            data_b = _png_bytes(frame_b)
            (frames_dir / 'frame-a.png').write_bytes(data_a)
            (frames_dir / 'frame-b.png').write_bytes(data_b)
            axes = {'a': float(axis_a), 'b': float(axis_b)}
            analysis = focus.analyze_calibration({'a': frame_a, 'b': frame_b}, axes)
            record = {
                'id': sid, 'kind': 'focus-session', 'name': name or '五针孔标定',
                'created': timestamp(), 'synthetic': bool(synthetic),
                'axes': axes,
                'sources': {'a': source_a or 'frame-a.png', 'b': source_b or 'frame-b.png'},
                'sha256': {'a': _sha(data_a), 'b': _sha(data_b)},
                'size': {'a': [int(frame_a.shape[1]), int(frame_a.shape[0])],
                         'b': [int(frame_b.shape[1]), int(frame_b.shape[0])]},
                'analysis': analysis,
            }
            _write_json(directory / 'session.json', record)
            return record

    def get_session(self, sid):
        return _read_json(self.sessions_dir / sid / 'session.json')

    def session_frame_path(self, sid, slot):
        path = self.sessions_dir / sid / 'frames' / f'frame-{slot}.png'
        if not path.exists():
            raise NotFound('找不到标定原片。')
        return path

    # ------------------------------------------------------------ 可签观测单

    def save_order(self, sid, settings=None, name=None):
        with self.lock:
            session = self.get_session(sid)
            analysis = session['analysis']
            decision = analysis['decision']

            adopted = decision['settings']
            if decision['status'] == focus.STATUS_HOLD or not decision.get('scope_keys'):
                # 证据不足、无可锁范围：只留标定记录，不接受任何“采用设置”
                adopted = None
                settings = None
            elif settings is not None:
                checked = focus.check_settings(analysis, settings, decision.get('scope_keys') or None)
                if not checked['lockable']:
                    from image_lab.validation import Invalid
                    raise Invalid('给定 z/u/v 不能对本单承诺范围的全部允许最佳轴位保证 ≤0.5 刻，不能锁定。')
                adopted = checked['settings']
                decision = json.loads(json.dumps(decision))  # 不改动草稿里的对象引用
                decision['settings'] = adopted
                decision['settings_override'] = True

            oid = uuid4().hex
            directory = self.orders_dir / oid
            frames_dir = directory / 'frames'
            returns_dir = directory / 'returns'
            frames_dir.mkdir(parents=True)
            returns_dir.mkdir(parents=True)
            for slot in ('a', 'b'):
                copyfile(self.session_frame_path(sid, slot), frames_dir / f'frame-{slot}.png')

            order = {
                'id': oid, 'kind': 'focus-order',
                'name': name or session.get('name') or '五针孔焦调单',
                'created': timestamp(), 'synthetic': session.get('synthetic', False),
                'session_id': sid,
                'axes': session['axes'],
                'sources': session.get('sources', {}),
                'sha256': session['sha256'],
                'size': session['size'],
                'card': analysis['card'],
                'analysis': analysis,
                'decision': decision,
                'status': decision['status'],
                'status_label': decision['status_label'],
                'scope_keys': decision['scope_keys'],
                'deliverables': decision['deliverables'],
                'adopted': adopted,
                'returns': [],
                'latest_verdict': None,
            }
            _write_json(directory / 'order.json', order)
            return order

    def create_order_direct(self, name, frame_a, frame_b, axis_a=0.0, axis_b=4.0,
                            source_a=None, source_b=None, settings=None, synthetic=False):
        session = self.create_session(name, frame_a, frame_b, axis_a, axis_b,
                                      source_a, source_b, synthetic=synthetic)
        return self.save_order(session['id'], settings=settings, name=name)

    def list_orders(self):
        summaries = []
        for path in self.orders_dir.glob('[0-9a-f]*/order.json'):
            try:
                order = json.loads(path.read_bytes())
            except (OSError, json.JSONDecodeError):
                continue
            latest = order.get('latest_verdict')
            summaries.append({
                'id': order['id'], 'name': order.get('name'), 'created': order['created'],
                'synthetic': order.get('synthetic', False),
                'status': order.get('status'), 'status_label': order.get('status_label'),
                'deliverables': order.get('deliverables'),
                'adopted': order.get('adopted'),
                'return_count': len(order.get('returns', [])),
                'latest_verdict': latest,
            })
        return sorted(summaries, key=lambda item: item['created'], reverse=True)

    def get_order(self, oid):
        return _read_json(self.orders_dir / oid / 'order.json')

    def order_dir(self, oid):
        path = self.orders_dir / oid
        if not (path / 'order.json').exists():
            raise NotFound('找不到这份焦调观测单。')
        return path

    def order_frame_path(self, oid, slot):
        path = self.order_dir(oid) / 'frames' / f'frame-{slot}.png'
        if not path.exists():
            raise NotFound('找不到标定原片。')
        return path

    # ------------------------------------------------------------ 回片验片

    def add_return(self, oid, name, field):
        with self.lock:
            order = self.get_order(oid)
            verification = focus.verify_return(order, field)
            rid = uuid4().hex
            directory = self.order_dir(oid) / 'returns'
            directory.mkdir(parents=True, exist_ok=True)
            data = _png_bytes(field)
            (directory / f'{rid}.png').write_bytes(data)
            record = {
                'id': rid, 'kind': 'focus-return', 'order_id': oid,
                'created': timestamp(), 'name': name or '回片',
                'sha256': _sha(data),
                'size': [int(field.shape[1]), int(field.shape[0])],
                'verification': verification,
            }
            _write_json(directory / f'{rid}.json', record)
            summary = {'id': rid, 'created': record['created'], 'name': record['name'],
                       'verdict': verification['verdict'],
                       'verdict_label': verification['verdict_label'],
                       'headline': verification['headline'],
                       'stars_to_supplement': verification.get('stars_to_supplement', []),
                       'sha256': record['sha256']}
            order.setdefault('returns', []).append(summary)
            order['latest_verdict'] = {k: summary[k] for k in
                                       ('id', 'verdict', 'verdict_label', 'headline', 'created')}
            _write_json(self.order_dir(oid) / 'order.json', order)
            return record

    def get_return(self, oid, rid):
        return _read_json(self.order_dir(oid) / 'returns' / f'{rid}.json')

    def return_image_path(self, oid, rid):
        path = self.order_dir(oid) / 'returns' / f'{rid}.png'
        if not path.exists():
            raise NotFound('找不到回片原片。')
        return path
