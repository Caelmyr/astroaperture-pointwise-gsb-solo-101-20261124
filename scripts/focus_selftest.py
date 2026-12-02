#!/usr/bin/env python3
"""五针孔焦调台端到端自检：算法场景 + Flask API + 持久化。

用法：python3 -B scripts/focus_selftest.py
仅用合成数据，不读取任何外部不可信文件。
"""
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from astro import focus, focus_demo, raster  # noqa: E402
from astro.web import create_app  # noqa: E402

PASS, FAIL = 0, 0
FAILURES = []


def check(name, condition, detail=''):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f'  PASS  {name}')
    else:
        FAIL += 1
        FAILURES.append((name, detail))
        print(f'  FAIL  {name}  {detail}')


def png_bytes(field):
    return raster.png(field)


def independent_w(field, card):
    """按题面公式独立重算 W，校验模块实现。"""
    cx, cy = card['x'], card['y']
    sky_vals = []
    for dy in range(-6, 7):
        for dx in range(-6, 7):
            d2 = dx * dx + dy * dy
            if 16 <= d2 <= 36 and field[cy + dy, cx + dx] < 65520:
                sky_vals.append(int(field[cy + dy, cx + dx]))
    sky = float(np.median(sky_vals))
    ap = [(cx + dx, cy + dy) for dy in range(-2, 3) for dx in range(-2, 3)
          if dx * dx + dy * dy <= 4]
    d_net = sum(int(field[y, x]) for x, y in ap) - len(ap) * sky
    probes = [(cx, cy - 1), (cx, cy + 1), (cx - 1, cy), (cx + 1, cy)]
    n4 = sum(int(field[y, x]) - sky for x, y in probes)
    return n4 / d_net, sky, d_net


def analyze_pair(fa, fb):
    return focus.analyze_calibration({'a': fa, 'b': fb}, {'a': 0.0, 'b': 4.0})


def order_from(fa, fb):
    an = analyze_pair(fa, fb)
    return {'analysis': an, 'decision': an['decision'], 'adopted': an['decision']['settings']}


# ---------------------------------------------------------------- 1. W 公式
print('\n[1] W 读数与题面公式一致（标准场景）')
fa, fb, ftrue, plane0 = focus_demo.scenario_calibration()
an = analyze_pair(fa, fb)
for slot_field, slot in ((fa, 'a'), (fb, 'b')):
    for card in focus.CARD:
        mod_w = an['readings'][slot][card['key']]['w']
        ind_w, sky, dnet = independent_w(slot_field, card)
        check(f'W {slot}/{card["key"]} 与独立重算一致', abs(mod_w - ind_w) < 1e-12,
              f'{mod_w!r} vs {ind_w!r}')
        check(f'W {slot}/{card["key"]} 落在标定律 0.001 带内（真值 f）',
              abs(mod_w - (focus.CAL_BASE + focus.CAL_GAIN *
                           ((0.0 if slot == "a" else 4.0) - ftrue[card["key"]]) ** 2)) <= 0.0015,
              f'w={mod_w:.5f}')

# ---------------------------------------------------------------- 2. 标准成功
print('\n[2] 标准成功场景 -> sign-both，设置保证真值全清')
d = an['decision']
check('判定 sign-both', d['status'] == focus.STATUS_SIGN_BOTH, d['status'])
s = d['settings']
check('设置在合法域', 0 <= s['z'] <= 4 and -1 <= s['u'] <= 1 and -1 <= s['v'] <= 1, str(s))
for card in focus.CARD:
    p = s['z'] + card['nx'] * s['u'] + card['ny'] * s['v']
    check(f'采用平面下 {card["key"]} 对真值 f 偏差≤0.5', abs(p - ftrue[card['key']]) <= 0.5 + 1e-9,
          f'p={p:.3f} f={ftrue[card["key"]]:.3f}')
check('拟合平面还原生成平面', abs(s['z'] - plane0[0]) < 1e-6 and abs(s['u'] - plane0[1]) < 1e-6
      and abs(s['v'] - plane0[2]) < 1e-6, str(s))
for star in an['stars']:
    check(f'{star["key"]} 允许 f 集包含真值',
          any(lo - 1e-6 <= ftrue[star['key']] <= hi + 1e-6 for lo, hi in star['f_allowed']),
          f'{star["f_allowed"]} vs {ftrue[star["key"]]:.3f}')

# ---------------------------------------------------------------- 3. 仅中心
print('\n[3] 四角矛盾需要超出 u/v 域 -> sign-detail')
f_c = {'center': 2.0, 'q_tl': 1.0, 'q_tr': 5.0, 'q_bl': -1.0, 'q_br': 3.0}
ta = focus_demo.w_for_plane(f_c, (2, 0, 0), axis=0)
tb = focus_demo.w_for_plane(f_c, (2, 0, 0), axis=4)
fa2 = focus_demo.paint_card(ta, seed=21)
fb2 = focus_demo.paint_card(tb, seed=22)
an2 = analyze_pair(fa2, fb2)
d2 = an2['decision']
check('判定 sign-detail', d2['status'] == focus.STATUS_SIGN_DETAIL, d2['status'])
check('中心承诺可锁', d2['evaluation']['detail']['lockable'])
check('both 不可锁', not d2['evaluation']['both']['lockable'],
      f"t*={d2['evaluation']['both']['t_star']}")
check('widefield 不可锁', not d2['evaluation']['widefield']['lockable'],
      f"t*={d2['evaluation']['widefield']['t_star']}")
check('both 最优偏差确实 >0.5', d2['evaluation']['both']['t_star'] > 0.5,
      str(d2['evaluation']['both']['t_star']))
sd = d2['settings']
check('中心设置 z≈2 且 u/v 中性', abs(sd['z'] - 2.0) < 0.05 and abs(sd['u']) < 0.05
      and abs(sd['v']) < 0.05, str(sd))
# 采用的中心平面必须真的让中心对真值清楚
pc = sd['z']
check('采用设置下中心对真值偏差≤0.5', abs(pc - f_c['center']) <= 0.5 + 1e-9, f'{pc} vs {f_c["center"]}')
check('说明中点名四角无证', '四角' in d2['explanation'] and '宽场' in d2['explanation'],
      d2['explanation'][:200])

# ---------------------------------------------------------------- 4. 仅四角
print('\n[4] 中心 f=-0.9 超出 z 可达 -> sign-widefield')
f_w = {'center': -0.9, 'q_tl': 0.0, 'q_tr': 0.0, 'q_bl': 0.0, 'q_br': 0.0}
ta = focus_demo.w_for_plane(f_w, (0, 0, 0), axis=0)
tb = focus_demo.w_for_plane(f_w, (0, 0, 0), axis=4)
fa3 = focus_demo.paint_card(ta, seed=31)
fb3 = focus_demo.paint_card(tb, seed=32)
an3 = analyze_pair(fa3, fb3)
d3 = an3['decision']
check('判定 sign-widefield', d3['status'] == focus.STATUS_SIGN_WIDE, d3['status'])
check('detail 不可锁', not d3['evaluation']['detail']['lockable'])
check('widefield 可锁', d3['evaluation']['widefield']['lockable'])
check('中心 z 最小仍偏 >0.5', d3['evaluation']['detail']['t_star'] > 0.5,
      str(d3['evaluation']['detail']['t_star']))

# ---------------------------------------------------------------- 5. 缺读 hold
print('\n[5] 中心饱和 + 一角饱和 -> hold 并指明星点')
fa4 = focus_demo.paint_card(focus_demo.w_for_plane(ftrue, plane0, axis=0), seed=41,
                            saturate={'center'})
fb4 = focus_demo.paint_card(focus_demo.w_for_plane(ftrue, plane0, axis=4), seed=42,
                            saturate={'q_tr'})
an4 = analyze_pair(fa4, fb4)
d4 = an4['decision']
check('判定 hold', d4['status'] == focus.STATUS_HOLD, d4['status'])
keys_missing = {m['key'] for m in d4['missing_stars']}
check('缺读名单含 center 与 q_tr', {'center', 'q_tr'} <= keys_missing, str(keys_missing))
center_read_a = an4['readings']['a']['center']
check('中心读数标记饱和无效', not center_read_a['valid'] and '饱和' in center_read_a['reason'])

# 净光不为正
fa5 = focus_demo.paint_card(focus_demo.w_for_plane(ftrue, plane0, axis=0), seed=51, dark={'q_bl'})
fb5 = focus_demo.paint_card(focus_demo.w_for_plane(ftrue, plane0, axis=4), seed=52)
an5 = analyze_pair(fa5, fb5)
qbl = an5['readings']['a']['q_bl']
check('暗星净光不为正', not qbl['valid'] and '净光不为正' in qbl['reason'], qbl['reason'])

# ---------------------------------------------------------------- 6. 回片判定
print('\n[6] 回片验片三态')
order1 = order_from(fa, fb)
# 6a 好回片
rg = focus_demo.paint_card(focus_demo.w_for_plane(ftrue, (2.05, 0.10, -0.06), None), seed=99)
vg = focus.verify_return(order1, rg)
check('好回片 confirmed', vg['verdict'] == focus.VERDICT_CONFIRMED, vg.get('verdict_label'))
check('confirmed 无待补星', vg['stars_to_supplement'] == [], str(vg['stars_to_supplement']))
# 6b 坏回片
rb = focus_demo.paint_card(focus_demo.w_for_plane(ftrue, (0.3, -0.9, 0.9), None), seed=98)
vb = focus.verify_return(order1, rb)
check('坏回片 rejected', vb['verdict'] == focus.VERDICT_REJECTED, vb.get('verdict_label'))
check('退片点名违背星', 'center' in vb['stars_to_supplement'], str(vb['stars_to_supplement']))
# 6c 边界模糊 -> pending
rp = focus_demo.paint_card(focus_demo.w_for_plane(ftrue, (2.5, 0.12, -0.08), None), seed=97)
vp = focus.verify_return(order1, rp)
check('边界回片 pending', vp['verdict'] == focus.VERDICT_PENDING, vp.get('verdict_label'))
check('pending 指明分歧星', len(vp['stars_to_supplement']) >= 1, str(vp['stars_to_supplement']))
# 6d 回片缺读
rs = focus_demo.paint_card(focus_demo.w_for_plane(ftrue, plane0, None), seed=96,
                           saturate={'q_tl'})
vs = focus.verify_return(order1, rs)
check('回片饱和 pending', vs['verdict'] == focus.VERDICT_PENDING, vs.get('verdict_label'))
check('补星名单含 q_tl', 'q_tl' in vs['stars_to_supplement'], str(vs['stars_to_supplement']))
# 6e 全部 W=0.60 -> 排除合法域 -> rejected
rimp = focus_demo.paint_card({k: 0.60 for k in focus.ALL_KEYS}, seed=95)
vi = focus.verify_return(order1, rimp)
check('无法解释回片 rejected', vi['verdict'] == focus.VERDICT_REJECTED, vi.get('verdict_label'))
# 6f hold 单不能验
vh = focus.verify_return({'analysis': an4, 'decision': an4['decision']}, rg)
check('hold 单返回 no-order', vh['verdict'] == focus.VERDICT_NO_ORDER, vh.get('verdict'))

# ---------------------------------------------------------------- 7. HTTP + 持久化
print('\n[7] Flask API 与持久化')
tmp = Path(tempfile.mkdtemp(prefix='astro-focus-test-'))
app = create_app(tmp)
client = app.test_client()

def post_order(f_a, f_b, extra=None):
    data = {'name': '自检焦调单',
            'frame_a': (io.BytesIO(png_bytes(f_a)), 'axis0.png'),
            'frame_b': (io.BytesIO(png_bytes(f_b)), 'axis4.png')}
    if extra:
        data.update(extra)
    return client.post('/astro/focus/orders', data=data, content_type='multipart/form-data')

resp = post_order(fa, fb)
check('POST /orders 201', resp.status_code == 201, f'{resp.status_code} {resp.get_data(as_text=True)[:300]}')
order = resp.get_json()
oid = order['id']
check('订单状态 sign-both', order['status'] == 'sign-both', order.get('status'))
check('订单含两张原片 sha', len(order['sha256']) == 2 and all(order['sha256'].values()))

resp = client.get('/astro/focus/orders')
check('订单列表 1 条', resp.status_code == 200 and len(resp.get_json()) == 1)
resp = client.get(f'/astro/focus/orders/{oid}')
check('GET 订单详情', resp.status_code == 200 and resp.get_json()['id'] == oid)

resp = client.get(f'/astro/focus/orders/{oid}/frames/a/preview.png')
check('标定预览 PNG', resp.status_code == 200 and resp.mimetype == 'image/png'
      and len(resp.data) > 100)
with Image.open(io.BytesIO(resp.data)) as im:
    check('预览为 80×80 8位', im.size == (80, 80) and im.mode == 'L', str(im.size) + im.mode)
resp = client.get(f'/astro/focus/orders/{oid}/frames/a/source.png')
check('16位原片下载', resp.status_code == 200)
with Image.open(io.BytesIO(resp.data)) as im:
    check('原片保持 I;16', im.mode in ('I;16', 'I;16L', 'I;16B'), im.mode)

resp = client.get(f'/astro/focus/orders/{oid}/frames/a/stars/center/diagnostics')
dj = resp.get_json()
check('诊断含 growth/profile', resp.status_code == 200 and 'growth' in dj and 'shape' in dj)

# 回片上传
resp = client.post(f'/astro/focus/orders/{oid}/returns',
                   data={'image': (io.BytesIO(png_bytes(rg)), 'return.png'), 'name': '好回片'},
                   content_type='multipart/form-data')
check('POST return 201', resp.status_code == 201, resp.get_data(as_text=True)[:300])
ret = resp.get_json()
rid = ret['id']
check('API 回片 confirmed', ret['verification']['verdict'] == 'confirmed',
      ret['verification'].get('verdict_label'))
resp = client.get(f'/astro/focus/orders/{oid}/returns/{rid}/preview.png')
check('回片预览 PNG', resp.status_code == 200 and resp.mimetype == 'image/png')
resp = client.get(f'/astro/focus/orders/{oid}')
check('订单追加回片摘要', len(resp.get_json()['returns']) == 1
      and resp.get_json()['latest_verdict']['verdict'] == 'confirmed')

# 坏回片
resp = client.post(f'/astro/focus/orders/{oid}/returns',
                    data={'image': (io.BytesIO(png_bytes(rb)), 'bad.png')},
                    content_type='multipart/form-data')
check('坏回片 API rejected', resp.status_code == 201
      and resp.get_json()['verification']['verdict'] == 'rejected')

# 两步会话 + 自定义设置校验
resp = client.post('/astro/focus/sessions', data={
    'name': '两步会话',
    'frame_a': (io.BytesIO(png_bytes(fa)), 'a.png'),
    'frame_b': (io.BytesIO(png_bytes(fb)), 'b.png')}, content_type='multipart/form-data')
check('POST session 201', resp.status_code == 201, resp.get_data(as_text=True)[:200])
sid = resp.get_json()['id']
resp = client.post(f'/astro/focus/sessions/{sid}/plane', json={'settings': {'z': 2.0, 'u': 0.12, 'v': -0.08}})
check('plane-check 可锁', resp.status_code == 200 and resp.get_json()['lockable'],
      resp.get_data(as_text=True)[:200])
resp = client.post(f'/astro/focus/sessions/{sid}/plane', json={'settings': {'z': 0.0, 'u': 1.0, 'v': 1.0}})
pc = resp.get_json()
check('plane-check 极端设置仍核算（不报错）', resp.status_code == 200 and isinstance(pc['lockable'], bool))
resp = client.post(f'/astro/focus/sessions/{sid}/save', json={})
check('save session 201', resp.status_code == 201 and resp.get_json()['id'])
# 非法 override 设置（对 sign-both 范围无法保证）
resp = client.post(f'/astro/focus/sessions/{sid}/save',
                   json={'settings': {'z': 0.0, 'u': 1.0, 'v': 1.0}})
check('非法设置保存被拒 400', resp.status_code == 400, f'{resp.status_code}')

# hold 场景（中心+一角饱和）保存为记录：status=hold 且不附带采用设置
resp = client.post('/astro/focus/sessions', data={
    'name': 'hold会话',
    'frame_a': (io.BytesIO(png_bytes(fa4)), 'a.png'),
    'frame_b': (io.BytesIO(png_bytes(fb4)), 'b.png')}, content_type='multipart/form-data')
check('hold session 创建 201', resp.status_code == 201, resp.get_data(as_text=True)[:200])
hsid = resp.get_json()['id']
resp = client.post(f'/astro/focus/sessions/{hsid}/save', json={})
horder = resp.get_json() if resp.status_code == 201 else {}
check('hold 保存 201 且 adopted 为空', resp.status_code == 201
      and horder.get('status') == 'hold' and horder.get('adopted') is None,
      resp.get_data(as_text=True)[:200])
# hold 单不能用于确认回验
resp = client.post(f'/astro/focus/orders/{horder.get("id","x")}/returns',
                   data={'image': (io.BytesIO(png_bytes(rg)), 'r.png')},
                   content_type='multipart/form-data')
check('hold 单回验返回 no-order', resp.status_code == 201
      and resp.get_json()['verification']['verdict'] == 'no-order', resp.get_data(as_text=True)[:200])

# demo
resp = client.post('/astro/focus/demo')
check('POST /demo 201 sign-both', resp.status_code == 201
      and resp.get_json()['status'] == 'sign-both', resp.get_data(as_text=True)[:200])

# 坏上传
resp = client.post('/astro/focus/orders', data={
    'frame_a': (io.BytesIO(b'not an image'), 'x.png'),
    'frame_b': (io.BytesIO(png_bytes(fb)), 'b.png')}, content_type='multipart/form-data')
check('非图像上传 400', resp.status_code == 400, str(resp.status_code))

# 持久化重开：用同一数据目录新建 app（模拟刷新/重启后选回）
app2 = create_app(tmp)
c2 = app2.test_client()
resp = c2.get('/astro/focus/orders')
listed = resp.get_json()
check('重启后订单仍在（4 单：直传/会话保存/demo/hold）', len(listed) == 4,
      f'{len(listed)}: {[o["name"] for o in listed]}')
reopen = c2.get(f'/astro/focus/orders/{oid}').get_json()
check('重开可见两次回片', len(reopen['returns']) == 2, str(len(reopen['returns'])))
check('重开可见标定分析与采用设置', reopen['adopted'] and reopen['analysis']['stars'])
# 磁盘上确有两张原片与回片文件
check('磁盘保留两张标定原片', (tmp / 'focus' / 'orders' / oid / 'frames' / 'frame-a.png').exists()
      and (tmp / 'focus' / 'orders' / oid / 'frames' / 'frame-b.png').exists())
check('磁盘保留回片原片', len(list((tmp / 'focus' / 'orders' / oid / 'returns').glob('*.png'))) == 2)

print(f'\n==== 结果：{PASS} 通过，{FAIL} 失败 ====')
if FAILURES:
    for name, detail in FAILURES:
        print(' -', name, detail)
    sys.exit(1)
print('全部自检通过。')
