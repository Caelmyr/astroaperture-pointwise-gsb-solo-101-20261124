"""五针孔焦调台的 HTTP API 与页面资源。"""

import json
from io import BytesIO
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file

from image_lab.validation import Invalid, number, object_value

from . import focus, focus_demo, photometry, raster
from .focus_store import FocusStore


def binary(data, media, filename=None):
    return send_file(BytesIO(data), mimetype=media, max_age=0,
                     as_attachment=filename is not None, download_name=filename)


def decode_upload(file):
    if file is None or not file.filename:
        raise Invalid('请选择一张 16 位灰度原片（PNG 或 TIFF）。')
    return raster.decode(file.stream.read(raster.MAX_UPLOAD + 1))


def axis_from_form(name, default):
    raw = request.form.get(name)
    if raw is None or str(raw).strip() == '':
        return float(default)
    return number(raw, name, -100, 100)


def make_blueprint(store: FocusStore):
    api = Blueprint('focus', __name__, url_prefix='/astro/focus')

    @api.get('/card')
    def card():
        return jsonify(focus.card_spec())

    # ------------------------------------------------------------ 标定会话

    @api.post('/sessions')
    def create_session():
        frame_a = decode_upload(request.files.get('frame_a'))
        frame_b = decode_upload(request.files.get('frame_b'))
        name = (request.form.get('name') or '五针孔标定').strip()[:84]
        axis_a = axis_from_form('axis_a', 0)
        axis_b = axis_from_form('axis_b', 4)
        record = store.create_session(
            name, frame_a, frame_b, axis_a, axis_b,
            source_a=Path(request.files['frame_a'].filename).name[:120],
            source_b=Path(request.files['frame_b'].filename).name[:120])
        return jsonify(record), 201

    @api.get('/sessions/<sid>')
    def get_session(sid):
        return jsonify(store.get_session(sid))

    @api.post('/sessions/<sid>/plane')
    def check_plane(sid):
        record = store.get_session(sid)
        body = object_value(request.get_json(silent=True), '平面设置')
        settings = object_value(body.get('settings'), 'z/u/v 设置')
        scope = body.get('scope_keys')
        if scope is not None:
            if not isinstance(scope, list) or any(k not in focus.ALL_KEYS for k in scope):
                raise Invalid('交付范围取值无效。')
        try:
            result = focus.check_settings(record['analysis'], settings, scope)
        except ValueError as error:
            raise Invalid(str(error)) from None
        return jsonify(result)

    @api.post('/sessions/<sid>/save')
    def save_session(sid):
        body = object_value(request.get_json(silent=True) or {}, '保存焦调单')
        settings = body.get('settings')
        name = (body.get('name') or '').strip()[:84] or None
        order = store.save_order(sid, settings=settings, name=name)
        return jsonify(order), 201

    # ------------------------------------------------------------ 整单（一次上传两张）

    @api.post('/orders')
    def create_order():
        frame_a = decode_upload(request.files.get('frame_a'))
        frame_b = decode_upload(request.files.get('frame_b'))
        name = (request.form.get('name') or '五针孔焦调单').strip()[:84]
        axis_a = axis_from_form('axis_a', 0)
        axis_b = axis_from_form('axis_b', 4)
        settings_raw = request.form.get('settings')
        settings = None
        if settings_raw:
            try:
                settings = json.loads(settings_raw)
            except json.JSONDecodeError:
                raise Invalid('settings 必须是 JSON 对象。') from None
        order = store.create_order_direct(
            name, frame_a, frame_b, axis_a, axis_b,
            source_a=Path(request.files['frame_a'].filename).name[:120],
            source_b=Path(request.files['frame_b'].filename).name[:120],
            settings=settings)
        return jsonify(order), 201

    @api.get('/orders')
    def list_orders():
        return jsonify(store.list_orders())

    @api.get('/orders/<oid>')
    def get_order(oid):
        return jsonify(store.get_order(oid))

    @api.get('/orders/<oid>/export.json')
    def export_order(oid):
        path = store.order_dir(oid) / 'order.json'
        return send_file(path, mimetype='application/json', as_attachment=True,
                         download_name=f'focus-order-{oid[:8]}.json')

    @api.get('/orders/<oid>/frames/<slot>/preview.png')
    def frame_preview(oid, slot):
        if slot not in ('a', 'b'):
            raise Invalid('标定帧槽位只能是 a 或 b。')
        field = raster.read(store.order_frame_path(oid, slot))
        black = request.args.get('black')
        white = request.args.get('white')
        low = number(black, '黑点', 0, 65535) if black not in (None, '') else None
        high = number(white, '白点', 0, 65536) if white not in (None, '') else None
        data = raster.preview(field, low, high, flag=request.args.get('saturated') == '1')
        return binary(data, 'image/png')

    @api.get('/orders/<oid>/frames/<slot>/source.png')
    def frame_source(oid, slot):
        if slot not in ('a', 'b'):
            raise Invalid('标定帧槽位只能是 a 或 b。')
        path = store.order_frame_path(oid, slot)
        return send_file(path, mimetype='image/png', as_attachment=True,
                         download_name=f'focus-calibration-{slot}-{oid[:8]}.png')

    @api.get('/orders/<oid>/frames/<slot>/stars/<key>/diagnostics')
    def frame_diagnostics(oid, slot, key):
        if key not in focus.CARD_BY_KEY:
            raise Invalid('工卡星点编号无效。')
        field = raster.read(store.order_frame_path(oid, slot))
        star = {'id': key, **focus.CARD_BY_KEY[key], 'radius': focus.APERTURE_RADIUS,
                'inner': focus.SKY_INNER, 'outer': focus.SKY_OUTER}
        exclusions = []
        return jsonify(growth=photometry.growth(field, star, exclusions),
                       shape=photometry.profile(field, star))

    # ------------------------------------------------------------ 回片验片

    @api.post('/orders/<oid>/returns')
    def add_return(oid):
        upload = request.files.get('image') or request.files.get('return_image')
        field = decode_upload(upload)
        name = (request.form.get('name') or '回片').strip()[:84]
        record = store.add_return(oid, name, field)
        return jsonify(record), 201

    @api.get('/orders/<oid>/returns/<rid>')
    def get_return(oid, rid):
        return jsonify(store.get_return(oid, rid))

    @api.get('/orders/<oid>/returns/<rid>/preview.png')
    def return_preview(oid, rid):
        record = store.get_return(oid, rid)
        path = store.return_image_path(oid, rid)
        field = raster.read(path)
        black = request.args.get('black')
        white = request.args.get('white')
        low = number(black, '黑点', 0, 65535) if black not in (None, '') else None
        high = number(white, '白点', 0, 65536) if white not in (None, '') else None
        data = raster.preview(field, low, high, flag=request.args.get('saturated') == '1')
        return binary(data, 'image/png')

    @api.get('/orders/<oid>/returns/<rid>/source.png')
    def return_source(oid, rid):
        path = store.return_image_path(oid, rid)
        return send_file(path, mimetype='image/png', as_attachment=True,
                         download_name=f'focus-return-{rid[:8]}.png')

    @api.get('/orders/<oid>/returns/<rid>/stars/<key>/diagnostics')
    def return_diagnostics(oid, rid, key):
        if key not in focus.CARD_BY_KEY:
            raise Invalid('工卡星点编号无效。')
        path = store.return_image_path(oid, rid)
        field = raster.read(path)
        star = {'id': key, **focus.CARD_BY_KEY[key], 'radius': focus.APERTURE_RADIUS,
                'inner': focus.SKY_INNER, 'outer': focus.SKY_OUTER}
        return jsonify(growth=photometry.growth(field, star, []),
                       shape=photometry.profile(field, star))

    # ------------------------------------------------------------ 内置练习卡

    @api.post('/demo')
    def demo_order():
        frame_a, frame_b, _f, plane = focus_demo.scenario_calibration()
        order = store.create_order_direct(
            '五针孔练习卡 · 标准成功场景', frame_a, frame_b, 0.0, 4.0,
            source_a='demo-axis-0.png', source_b='demo-axis-4.png', synthetic=True)
        order['demo_plane'] = {'z': plane[0], 'u': plane[1], 'v': plane[2]}
        from .focus_store import _write_json
        _write_json(store.order_dir(order['id']) / 'order.json', order)
        return jsonify(order), 201

    return api
