"""五针孔教具的焦宽 W 标定、平探测面锁定与回片联合验片。

工卡（教学卡）固定为 80×80 像素、坐标从 0 起算：

* 中心针孔      (40,40)  归一坐标 (0,0)   —— 细节照
* 四角针孔      (16,16)  (-1,-1)
                (64,16)  ( 1,-1)
                (16,64)  (-1, 1)
                (64,64)  ( 1, 1)        —— 整组清楚才交宽场校验

孔径半径 2，天空环内/外半径 4/6（沿用旧孔径测光的中位数扣天与饱和约定）。

焦宽读数 W（全部来自 16 位原值，不使用拉伸图）：

    sky   = 天空环内有效像素中位数
    D     = 整颗 r=2 原孔径净光 = Σ_{d²≤4}(I−sky)
    P     = 离格心恰好 1 原像的上下左右四个像素
    N4    = Σ_{p∈P}(I_p − sky)
    W     = N4 / D

标定律（工卡）：W = 0.10 + 0.02·(实际轴位 − f)²，容差 ±0.001（含两端），
每颗针孔自己的最佳轴位 f∈[−1,5] 刻。两张标定原片的实际轴位已知为 0 与 4。

正式只锁一张平探测面：归一位置 (x,y) 处实际轴位 z + u·x + v·y，
z∈[0,4]、u,v∈[−1,1]；某颗与自己最佳轴位相差至多 0.5 刻算清楚（含端）。

回片验片时，只用回片五颗 W 与原标定，枚举能共同说明同一平面的全部解释；
原片轴位与计划设置都不得作为回验证据。
"""

from itertools import product
import math

import numpy as np
from scipy.optimize import linprog, lsq_linear

from .raster import SATURATION

# ---------------------------------------------------------------- 工卡常量

CARD_SIZE = (80, 80)
APERTURE_RADIUS = 2
SKY_INNER = 4
SKY_OUTER = 6
SKY_MIN_PIXELS = 12

CAL_BASE = 0.10
CAL_GAIN = 0.02
CAL_TOL = 0.001
F_MIN = -1.0
F_MAX = 5.0
CLEARANCE = 0.5

Z_BOUNDS = (0.0, 4.0)
SLOPE_BOUNDS = (-1.0, 1.0)

EPS = 1e-9

CARD = [
    {'key': 'center', 'name': '中心针孔', 'short': '中心', 'group': 'center',
     'x': 40, 'y': 40, 'nx': 0.0, 'ny': 0.0},
    {'key': 'q_tl', 'name': '左上角针孔', 'short': '左上', 'group': 'corner',
     'x': 16, 'y': 16, 'nx': -1.0, 'ny': -1.0},
    {'key': 'q_tr', 'name': '右上角针孔', 'short': '右上', 'group': 'corner',
     'x': 64, 'y': 16, 'nx': 1.0, 'ny': -1.0},
    {'key': 'q_bl', 'name': '左下角针孔', 'short': '左下', 'group': 'corner',
     'x': 16, 'y': 64, 'nx': -1.0, 'ny': 1.0},
    {'key': 'q_br', 'name': '右下角针孔', 'short': '右下', 'group': 'corner',
     'x': 64, 'y': 64, 'nx': 1.0, 'ny': 1.0},
]
CARD_BY_KEY = {star['key']: star for star in CARD}
CENTER_KEY = 'center'
CORNER_KEYS = ['q_tl', 'q_tr', 'q_bl', 'q_br']
ALL_KEYS = [star['key'] for star in CARD]

# 交付范围：detail=中心细节照；widefield=四角整组宽场校验；both=同时锁定
SCOPE_KEYS = {
    'detail': [CENTER_KEY],
    'widefield': CORNER_KEYS,
    'both': ALL_KEYS,
}
SCOPE_LABELS = {'detail': '中心细节照', 'widefield': '四角宽场校验', 'both': '中心＋四角'}

STATUS_SIGN_BOTH = 'sign-both'
STATUS_SIGN_DETAIL = 'sign-detail'
STATUS_SIGN_WIDE = 'sign-widefield'
STATUS_HOLD = 'hold'

VERDICT_CONFIRMED = 'confirmed'
VERDICT_PENDING = 'pending'
VERDICT_REJECTED = 'rejected'
VERDICT_NO_ORDER = 'no-order'


def card_spec():
    """返回可 JSON 化的工卡与标定常量。"""
    return {
        'size': list(CARD_SIZE),
        'coordinate_origin': '左上第一个像素为 (0,0)，坐标从 0 起算',
        'stars': [dict(star) for star in CARD],
        'radii': {'aperture': APERTURE_RADIUS, 'sky_inner': SKY_INNER, 'sky_outer': SKY_OUTER},
        'calibration': {'base': CAL_BASE, 'gain': CAL_GAIN, 'tol': CAL_TOL,
                        'f_min': F_MIN, 'f_max': F_MAX, 'clearance': CLEARANCE,
                        'law': 'W = 0.10 + 0.02*(实际轴位 - f)^2',
                        'axes': [0, 4]},
        'plane': {'z_bounds': list(Z_BOUNDS), 'u_bounds': list(SLOPE_BOUNDS),
                  'formula': 'axis(x,y) = z + u*x + v*y'},
    }


# ---------------------------------------------------------------- W 实读

def _offsets(radius):
    return [(dx, dy) for dy in range(-radius, radius + 1)
            for dx in range(-radius, radius + 1) if dx * dx + dy * dy <= radius * radius]


APERTURE_OFFSETS = _offsets(APERTURE_RADIUS)
SKY_OFFSETS = [(dx, dy) for dy in range(-SKY_OUTER, SKY_OUTER + 1)
               for dx in range(-SKY_OUTER, SKY_OUTER + 1)
               if SKY_INNER ** 2 <= dx * dx + dy * dy <= SKY_OUTER ** 2]
PROBE_DIRS = [('上', 0, -1), ('下', 0, 1), ('左', -1, 0), ('右', 1, 0)]


def read_focus_w(field, card):
    """按工卡固定位置读取一颗针孔的 W 与全部诊断事实。

    坐标一律取工卡整数格心；不做重心重定位。返回 dict，valid=False 时
    w 为 None 并给出中文原因（孔径不全/饱和/无可用天空/净光不为正）。
    """
    height, width = field.shape
    cx, cy = int(card['x']), int(card['y'])

    ap_coords = [(cx + dx, cy + dy) for dx, dy in APERTURE_OFFSETS]
    incomplete = any(x < 0 or y < 0 or x >= width or y >= height for x, y in ap_coords)
    ap_values = [int(field[y, x]) for x, y in ap_coords]
    saturated = sum(1 for value in ap_values if value >= SATURATION)
    peak = max(ap_values)

    ring_coords = [(cx + dx, cy + dy) for dx, dy in SKY_OFFSETS]
    sky_values = [int(field[y, x]) for x, y in ring_coords
                  if 0 <= x < width and 0 <= y < height and int(field[y, x]) < SATURATION]
    sky_pixels = len(sky_values)

    probes = []
    for direction, dx, dy in PROBE_DIRS:
        px, py = cx + dx, cy + dy
        inside = 0 <= px < width and 0 <= py < height
        value = int(field[py, px]) if inside else None
        probes.append({'direction': direction, 'dx': dx, 'dy': dy, 'x': px, 'y': py,
                       'inside': inside, 'value': value, 'net': None})

    reading = {
        'key': card['key'], 'name': card['name'], 'x': cx, 'y': cy,
        'valid': False, 'w': None,
        'numerator': None, 'denominator': None,
        'sky': None, 'sky_pixels': sky_pixels, 'aperture_pixels': len(ap_coords),
        'peak': peak, 'saturated': saturated,
        'aperture_sum': sum(ap_values),
        'probes': probes, 'reasons': [], 'reason': None,
    }

    if incomplete:
        reading['reasons'].append('孔径不全（r=2 原孔径越出画幅）')
    if saturated:
        reading['reasons'].append(f'星点饱和（孔径内 {saturated} 个像素 ≥ {SATURATION} ADU）')
    if sky_pixels < SKY_MIN_PIXELS:
        reading['reasons'].append(f'没有可用天空（环内有效像素 {sky_pixels} < {SKY_MIN_PIXELS}）')

    if not reading['reasons']:
        sky = float(np.median(np.asarray(sky_values, dtype=np.float64)))
        denominator = float(sum(ap_values)) - len(ap_values) * sky
        for probe in probes:
            probe['net'] = None if probe['value'] is None else probe['value'] - sky
        numerator = float(sum(probe['net'] for probe in probes
                              if probe['net'] is not None))
        reading['sky'] = sky
        reading['denominator'] = denominator
        reading['numerator'] = numerator
        if denominator <= 0:
            reading['reasons'].append('扣天空后整颗原孔径净光不为正')
        elif not all(math.isfinite(probe['net']) for probe in probes):
            reading['reasons'].append('探针像素越界，四点净光不完整')
        else:
            w = numerator / denominator
            if not math.isfinite(w):
                reading['reasons'].append('焦宽读数非有限值')
            else:
                reading['w'] = w
                reading['valid'] = True

    reading['reason'] = reading['reasons'][0] if reading['reasons'] else None
    return reading


def read_frame(field):
    """读取整张工卡五颗针孔。返回 {key: reading}，顺序同 CARD。"""
    return {card['key']: read_focus_w(field, card) for card in CARD}


# ---------------------------------------------------------------- 区间运算

def merge_intervals(intervals, eps=EPS):
    """合并相交/相接区间，输入 [(lo, hi), ...]，输出有序不相交区间。"""
    cleaned = []
    for lo, hi in intervals:
        if lo is None or hi is None or not (math.isfinite(lo) and math.isfinite(hi)):
            continue
        if hi < lo - eps:
            continue
        cleaned.append((min(lo, hi), max(lo, hi)))
    cleaned.sort()
    merged = []
    for lo, hi in cleaned:
        if not merged or lo > merged[-1][1] + eps:
            merged.append([lo, hi])
        else:
            merged[-1][1] = max(merged[-1][1], hi)
    return [(lo, hi) for lo, hi in merged]


def intersect_intervals(left, right, eps=EPS):
    """两组区间的交。"""
    result = []
    for lo1, hi1 in left:
        for lo2, hi2 in right:
            lo, hi = max(lo1, lo2), min(hi1, hi2)
            if lo <= hi + eps:
                result.append((lo, hi))
    return merge_intervals(result, eps)


def clip_interval(lo, hi, bounds):
    lo = max(lo, bounds[0])
    hi = min(hi, bounds[1])
    if lo <= hi + EPS:
        return [(lo, hi)]
    return []


def distance_band(w, tol=CAL_TOL, base=CAL_BASE, gain=CAL_GAIN):
    """由一个实读 W 反推 d=|实际轴位−f| 的允许区间 [d_lo, d_hi]。

    条件 |base + gain·d² − w| ≤ tol。读数低于标定曲线最低值容差带时返回 None。
    """
    if w is None or not math.isfinite(w):
        return None
    d2_hi = (w + tol - base) / gain
    d2_lo = max(0.0, (w - tol - base) / gain)
    if d2_hi < -1e-10:
        return None
    d2_hi = max(0.0, d2_hi)
    return math.sqrt(d2_lo), math.sqrt(d2_hi)


def f_intervals_from_reading(w, axis, f_bounds=(F_MIN, F_MAX)):
    """单张照片的一个 W 读数在给定实际轴位下允许的 f 区间（并裁到 f 域）。"""
    band = distance_band(w)
    if band is None:
        return []
    d_lo, d_hi = band
    raw = [(axis - d_hi, axis - d_lo), (axis + d_lo, axis + d_hi)]
    return merge_intervals([iv for pair in raw for iv in clip_interval(*pair, f_bounds)])


def f_estimate_from_pair(w_a, axis_a, w_b, axis_b):
    """用同一颗星两照实读的差分离线收束 f 的点估计。

    W_b − W_a = k·(a_b−a_a)·(a_b+a_a−2f)，故
    f = (a_a+a_b)/2 − (W_b−W_a)/(2k·(a_b−a_a))。
    """
    if w_a is None or w_b is None or abs(axis_b - axis_a) < 1e-12:
        return None
    value = ((axis_a + axis_b) / 2.0
             - (w_b - w_a) / (2.0 * CAL_GAIN * (axis_b - axis_a)))
    if not math.isfinite(value):
        return None
    return min(F_MAX, max(F_MIN, value))


def calibrate_star(card, readings_by_slot, axes):
    """汇总一颗星在两张标定照上的实读，给出仍允许的全部 f 区间。

    readings_by_slot: {'a': reading, 'b': reading}；axes: {'a': 0, 'b': 4}。
    """
    ra = readings_by_slot.get('a') or {}
    rb = readings_by_slot.get('b') or {}
    wa, wb = ra.get('w'), rb.get('w')
    aa, ab = float(axes['a']), float(axes['b'])

    issues = []
    intervals_a = f_intervals_from_reading(wa, aa) if ra.get('valid') else []
    intervals_b = f_intervals_from_reading(wb, ab) if rb.get('valid') else []

    if not ra.get('valid'):
        issues.append(f"轴位 {_axis_label(aa)} 照片缺读：{ra.get('reason') or '未读取'}")
    if not rb.get('valid'):
        issues.append(f"轴位 {_axis_label(ab)} 照片缺读：{rb.get('reason') or '未读取'}")

    allowed = intersect_intervals(intervals_a, intervals_b) if ra.get('valid') and rb.get('valid') else []
    common = bool(allowed)
    if ra.get('valid') and rb.get('valid') and not common:
        issues.append('两张照的 W 无法由同一条工卡标定律与同一个最佳轴位 f 共同解释（共同标定不成立）')

    f_hat = f_estimate_from_pair(wa, aa, wb, ab) if ra.get('valid') and rb.get('valid') else None
    if f_hat is None and allowed:
        f_hat = (allowed[0][0] + allowed[0][1]) / 2.0
    if f_hat is not None:
        f_hat = min(F_MAX, max(F_MIN, f_hat))

    residuals = {}
    if f_hat is not None:
        for slot, w, axis in (('a', wa, aa), ('b', wb, ab)):
            model = CAL_BASE + CAL_GAIN * (axis - f_hat) ** 2
            residuals[slot] = abs(model - w) if w is not None else None

    width = sum(hi - lo for lo, hi in allowed)
    return {
        'key': card['key'], 'name': card['name'], 'short': card.get('short', card['name']),
        'group': card['group'],
        'x': card['x'], 'y': card['y'], 'nx': card['nx'], 'ny': card['ny'],
        'readings': {'a': ra, 'b': rb},
        'axes': {'a': aa, 'b': ab},
        'f_allowed': [[round(lo, 9), round(hi, 9)] for lo, hi in allowed],
        'f_estimate': round(f_hat, 6) if f_hat is not None else None,
        'f_interval_width': round(width, 6),
        'pair_residual': {k: (round(v, 7) if v is not None else None) for k, v in residuals.items()},
        'calibration_ok': common,
        'issues': issues,
    }


def _axis_label(value):
    return ('%g' % value)


# ---------------------------------------------------------------- 平面锁定

def plane_linear_rows(keys, stars_by_key, use_hull=True):
    """构造稳健清晰约束的线性不等式 A_ub·θ ≤ b_ub（θ=[z,u,v]）。

    对每颗星，要求对其全部仍允许的 f（取区间并集的最小/最大包络）都满足
    |p_i(θ)−f| ≤ CLEARANCE：
        p_i ≤ f_min + C  ->  [1,nx,ny]·θ ≤ f_min + C
        p_i ≥ f_max − C  ->  [-1,-nx,-ny]·θ ≤ C − f_max
    """
    rows, bounds = [], []
    for key in keys:
        star = stars_by_key[key]
        intervals = star['f_allowed']
        if not intervals:
            continue
        f_min = min(lo for lo, hi in intervals)
        f_max = max(hi for lo, hi in intervals)
        nx, ny = star['nx'], star['ny']
        rows.append(([1.0, nx, ny], f_min + CLEARANCE))
        rows.append(([-1.0, -nx, -ny], CLEARANCE - f_max))
    # 合法设置盒
    rows.extend([([1.0, 0.0, 0.0], Z_BOUNDS[1]), ([-1.0, 0.0, 0.0], -Z_BOUNDS[0]),
                 ([0.0, 1.0, 0.0], SLOPE_BOUNDS[1]), ([0.0, -1.0, 0.0], -SLOPE_BOUNDS[0]),
                 ([0.0, 0.0, 1.0], SLOPE_BOUNDS[1]), ([0.0, 0.0, -1.0], -SLOPE_BOUNDS[0])])
    a_ub = np.asarray([row for row, _ in rows], dtype=np.float64)
    b_ub = np.asarray([value for _, value in rows], dtype=np.float64)
    return a_ub, b_ub


def lp_feasible(a_ub, b_ub, bounds=None):
    result = linprog(np.zeros(a_ub.shape[1]), A_ub=a_ub, b_ub=b_ub,
                     bounds=bounds or [(Z_BOUNDS[0], Z_BOUNDS[1]),
                                       (SLOPE_BOUNDS[0], SLOPE_BOUNDS[1]),
                                       (SLOPE_BOUNDS[0], SLOPE_BOUNDS[1])],
                     method='highs')
    return result.success, (result.x.tolist() if result.success else None)


def robust_worst_distance(theta, keys, stars_by_key):
    """给定平面 θ，返回每颗星对其全部允许 f 的最差 |axis−f| 与全局最大值。"""
    z, u, v = theta
    per_star = {}
    worst_global = 0.0
    for key in keys:
        star = stars_by_key[key]
        p = z + star['nx'] * u + star['ny'] * v
        intervals = star['f_allowed']
        if not intervals:
            per_star[key] = {'axis': p, 'worst': None, 'clear': False}
            continue
        f_min = min(lo for lo, hi in intervals)
        f_max = max(hi for lo, hi in intervals)
        worst = max(p - f_min, f_max - p)  # max_{f∈[f_min,f_max]} |p−f|
        worst = max(0.0, worst)
        per_star[key] = {'axis': p, 'worst': worst, 'clear': worst <= CLEARANCE + 1e-7}
        worst_global = max(worst_global, worst)
    return worst_global, per_star


def minimax_plane(keys, stars_by_key):
    """求 θ∈合法盒 使 max_{i,f∈F_i}|p_i(θ)−f| 最小（LP，变量 [z,u,v,t]）。"""
    rows, b = [], []
    for key in keys:
        star = stars_by_key[key]
        intervals = star['f_allowed']
        if not intervals:
            return None
        f_min = min(lo for lo, hi in intervals)
        f_max = max(hi for lo, hi in intervals)
        nx, ny = star['nx'], star['ny']
        # t ≥ p − f_min  -> p − t ≤ f_min
        rows.append([1.0, nx, ny, -1.0])
        b.append(f_min)
        # t ≥ f_max − p  -> −p − t ≤ −f_max
        rows.append([-1.0, -nx, -ny, -1.0])
        b.append(-f_max)
    a_ub = np.asarray(rows, dtype=np.float64)
    b_ub = np.asarray(b, dtype=np.float64)
    bounds = [(Z_BOUNDS[0], Z_BOUNDS[1]), (SLOPE_BOUNDS[0], SLOPE_BOUNDS[1]),
              (SLOPE_BOUNDS[0], SLOPE_BOUNDS[1]), (0.0, 20.0)]
    result = linprog([0.0, 0.0, 0.0, 1.0], A_ub=a_ub, b_ub=b_ub, bounds=bounds, method='highs')
    if not result.success:
        return None
    theta = [float(result.x[0]), float(result.x[1]), float(result.x[2])]
    t_star = float(result.x[3])
    return {'theta': theta, 't_star': max(0.0, t_star)}


def ls_plane(keys, stars_by_key, ridge=1e-6):
    """对各星 f 点估计做有界最小二乘平面拟合（斜率带轻微岭项以处理欠定）。"""
    design, target, ridge_rows = [], [], []
    for key in keys:
        star = stars_by_key[key]
        if star.get('f_estimate') is None:
            continue
        design.append([1.0, star['nx'], star['ny']])
        target.append(star['f_estimate'])
    if not design:
        return None
    a = np.asarray(design, dtype=np.float64)
    y = np.asarray(target, dtype=np.float64)
    if ridge:
        a = np.vstack([a, [[0.0, math.sqrt(ridge), 0.0], [0.0, 0.0, math.sqrt(ridge)]]])
        y = np.concatenate([y, [0.0, 0.0]])
    result = lsq_linear(a, y, bounds=([Z_BOUNDS[0], SLOPE_BOUNDS[0], SLOPE_BOUNDS[0]],
                                      [Z_BOUNDS[1], SLOPE_BOUNDS[1], SLOPE_BOUNDS[1]]),
                        tol=1e-12, max_iter=200)
    return [float(v) for v in result.x]


def evaluate_scope(scope_keys, stars_by_key):
    """评估一个交付范围能否被一张平面稳健锁定。

    稳健含义：采用 θ 后，范围内每颗星对其标定仍允许的【全部】 f 都满足 ≤0.5。
    """
    usable = [k for k in scope_keys if stars_by_key.get(k, {}).get('calibration_ok')]
    missing = [k for k in scope_keys if k not in usable]
    if missing:
        return {'scope_keys': scope_keys, 'lockable': False, 'adopted': None,
                'basis': None, 't_star': None, 'per_star': {}, 'missing_keys': missing,
                'reason': '范围内有星点缺少两照共同标定'}

    a_ub, b_ub = plane_linear_rows(usable, stars_by_key)
    feasible, _ = lp_feasible(a_ub, b_ub)
    mm = minimax_plane(usable, stars_by_key)
    ls = ls_plane(usable, stars_by_key)

    candidate = None
    basis = None
    t_ls = None
    if ls is not None:
        t_ls, per_ls = robust_worst_distance(ls, usable, stars_by_key)
        if t_ls <= CLEARANCE + 1e-7:
            candidate, basis = ls, 'least-squares'
    if candidate is None and mm is not None and mm['t_star'] <= CLEARANCE + 1e-7:
        candidate, basis = mm['theta'], 'minimax'
    if candidate is None and feasible:
        # 理论上 minimax 已覆盖；兜底取可行点
        _, theta = lp_feasible(a_ub, b_ub)
        candidate, basis = theta, 'feasible'

    lockable = candidate is not None
    worst, per_star = (robust_worst_distance(candidate, usable, stars_by_key)
                       if lockable else (mm['t_star'] if mm else None, {}))
    return {
        'scope_keys': scope_keys,
        'lockable': lockable,
        'adopted': _settings(candidate) if lockable else None,
        'basis': basis,
        'ls_settings': _settings(ls) if ls is not None else None,
        'minimax': {'settings': _settings(mm['theta']), 't_star': round(mm['t_star'], 6)} if mm else None,
        't_star': round(mm['t_star'], 6) if mm else None,
        'worst_distance': round(worst, 6) if worst is not None else None,
        'per_star': {k: {'axis': round(v['axis'], 5),
                         'worst_distance': round(v['worst'], 5) if v['worst'] is not None else None,
                         'clear': v['clear']} for k, v in per_star.items()},
        'missing_keys': [],
        'reason': None if lockable else _infeasible_reason(scope_keys, stars_by_key, mm),
    }


def _settings(theta):
    z, u, v = theta
    return {'z': round(float(z), 6), 'u': round(float(u), 6), 'v': round(float(v), 6)}


def _infeasible_reason(scope_keys, stars_by_key, mm):
    if mm is None:
        return '合法设置域内不存在满足清晰限的平面'
    limiting = []
    if mm:
        z, u, v = mm['theta']
        for key in scope_keys:
            star = stars_by_key[key]
            p = z + star['nx'] * u + star['ny'] * v
            intervals = star['f_allowed']
            f_min = min(lo for lo, hi in intervals)
            f_max = max(hi for lo, hi in intervals)
            worst = max(p - f_min, f_max - p)
            if worst > CLEARANCE + 1e-7:
                limiting.append(f"{star.get('short') or star['name']} 最差偏 {worst:.2f} 刻")
    text = f'在 z∈[0,4]、u,v∈[−1,1] 内，最优平面的稳健最差偏差为 {mm["t_star"]:.2f} 刻（限 0.5）'
    if limiting:
        text += '；限制星：' + '、'.join(limiting[:4])
    return text


def choose_order_decision(calibrated):
    """根据五颗星的标定结果，给出本次可锁定的交付范围与采用设置。"""
    by_key = {star['key']: star for star in calibrated}
    ev_both = evaluate_scope(SCOPE_KEYS['both'], by_key)
    ev_detail = evaluate_scope(SCOPE_KEYS['detail'], by_key)
    ev_wide = evaluate_scope(SCOPE_KEYS['widefield'], by_key)

    missing_all = [star['key'] for star in calibrated if not star['calibration_ok']]

    if ev_both['lockable']:
        status = STATUS_SIGN_BOTH
        scope = SCOPE_KEYS['both']
        chosen = ev_both
        headline = '可签单：中心细节照与四角宽场校验可由同一张平面同时锁定'
        deliverables = {'detail': True, 'widefield': True}
    elif ev_detail['lockable']:
        status = STATUS_SIGN_DETAIL
        scope = SCOPE_KEYS['detail']
        chosen = ev_detail
        headline = '可签单：本次只能真正锁定中心针孔的细节照'
        deliverables = {'detail': True, 'widefield': False}
    elif ev_wide['lockable']:
        status = STATUS_SIGN_WIDE
        scope = SCOPE_KEYS['widefield']
        chosen = ev_wide
        headline = '可签单：本次只能真正锁定四角整组的宽场校验'
        deliverables = {'detail': False, 'widefield': True}
    else:
        status = STATUS_HOLD
        scope = []
        chosen = None
        headline = '暂不开可签的单：标定证据不足以锁定任何交付项'
        deliverables = {'detail': False, 'widefield': False}

    explanation = _decision_explanation(status, ev_both, ev_detail, ev_wide, missing_all, by_key)
    return {
        'status': status,
        'status_label': {
            STATUS_SIGN_BOTH: '可签 · 中心＋四角全清',
            STATUS_SIGN_DETAIL: '可签 · 仅中心细节',
            STATUS_SIGN_WIDE: '可签 · 仅四角宽场',
            STATUS_HOLD: '待证 · 暂不可签',
        }[status],
        'headline': headline,
        'scope_keys': scope,
        'deliverables': deliverables,
        'settings': chosen['adopted'] if chosen else None,
        'choice_basis': chosen['basis'] if chosen else None,
        'evaluation': {'both': ev_both, 'detail': ev_detail, 'widefield': ev_wide},
        'missing_stars': _missing_star_reports(calibrated),
        'explanation': explanation,
    }


def _missing_star_reports(calibrated):
    reports = []
    for star in calibrated:
        if not star['calibration_ok']:
            reports.append({'key': star['key'], 'name': star['name'], 'short': star['name'],
                            'issues': star['issues']})
    return reports


def _decision_explanation(status, ev_both, ev_detail, ev_wide, missing_all, by_key):
    lines = []
    if status == STATUS_SIGN_BOTH:
        s = ev_both['adopted']
        lines.append(f"采用平面 z={s['z']:.3f}、u={s['u']:+.3f}、v={s['v']:+.3f}（{ev_both['basis']}）。")
        lines.append('对五颗星标定仍允许的全部最佳轴位逐一核算，最大稳健偏差 '
                     f"{ev_both['worst_distance']:.3f} 刻 ≤ 0.5，中心与四角在同一平面下都算清楚。")
        if missing_all:
            lines.append('注意：仍有星点标定不完整：' + '、'.join(missing_all) + '（不影响本范围结论的部分不纳入承诺）。')
        return '\n'.join(lines)

    if status == STATUS_SIGN_DETAIL:
        s = ev_detail['adopted']
        lines.append(f"中心针孔可由 z={s['z']:.3f}（u、v 取中性/拟合值 {s['u']:+.3f}、{s['v']:+.3f}）稳健锁定，"
                     f"最差偏差 {ev_detail['worst_distance']:.3f} 刻 ≤ 0.5，故本单实际交【中心细节照】。")
        if ev_both['reason']:
            lines.append('四角与中心共用一张平面时：' + ev_both['reason'] + '。')
        if ev_wide['lockable']:
            lines.append('四角单独成组虽可锁定（' + ev_wide['headline'] if 'headline' in ev_wide else
                         f"四角单独最优偏差 {ev_wide['worst_distance']:.3f} 刻），"
                         '但不存在能同时保住中心与整组四角的合法平面，故宽场校验本单无证可交。')
        else:
            lines.append('四角整组：' + (ev_wide['reason'] or '无法在合法平面域内稳健锁定') + '，宽场校验没有证。')
        for key in CORNER_KEYS:
            star = by_key[key]
            if not star['calibration_ok']:
                lines.append(f"· {star['name']}：{'; '.join(star['issues'])}")
        return '\n'.join(lines)

    if status == STATUS_SIGN_WIDE:
        s = ev_wide['adopted']
        lines.append(f"四角整组可由 z={s['z']:.3f}、u={s['u']:+.3f}、v={s['v']:+.3f} 稳健锁定，"
                     f"最差偏差 {ev_wide['worst_distance']:.3f} 刻 ≤ 0.5，故本单实际交【四角宽场校验】。")
        lines.append('中心针孔：' + (ev_detail['reason'] or '无法在 z∈[0,4] 内使其对全部允许 f 都偏差 ≤0.5')
                     + '，中心细节照本单无证可交。')
        return '\n'.join(lines)

    # hold
    if ev_detail['reason']:
        lines.append('中心针孔：' + ev_detail['reason'])
    if ev_wide['reason']:
        lines.append('四角整组：' + ev_wide['reason'])
    for star in by_key.values():
        if not star['calibration_ok']:
            lines.append(f"· {star['name']}：{'; '.join(star['issues'])}")
    lines.append('请按上述缺读星点补拍同标定原片（轴位 0 与 4 各一张）后重新开单；在此之前不生成可签的单。')
    return '\n'.join(lines)


# ---------------------------------------------------------------- 整次标定分析

def analyze_calibration(frames, axes):
    """frames: {'a': uint16 ndarray, 'b': uint16 ndarray}；axes: {'a':0,'b':4}。

    返回完整分析 dict（可 JSON 化），包含每星实读、f 允许集与开单决策。
    """
    reads_a = read_frame(frames['a'])
    reads_b = read_frame(frames['b'])
    calibrated = [calibrate_star(card, {'a': reads_a[card['key']], 'b': reads_b[card['key']]}, axes)
                  for card in CARD]
    decision = choose_order_decision(calibrated)
    common_all = all(star['calibration_ok'] for star in calibrated)
    return {
        'card': card_spec(),
        'axes': {'a': float(axes['a']), 'b': float(axes['b'])},
        'readings': {'a': reads_a, 'b': reads_b},
        'stars': calibrated,
        'calibration': {
            'law': f'W = {CAL_BASE:.2f} + {CAL_GAIN:.2f}·(实际轴位−f)²',
            'tol': CAL_TOL, 'f_range': [F_MIN, F_MAX], 'clearance': CLEARANCE,
            'common_all': common_all,
            'valid_star_count': sum(1 for s in calibrated if s['calibration_ok']),
            'issues': [issue for star in calibrated for issue in star['issues']],
        },
        'decision': decision,
    }


def check_settings(analysis, settings, scope_keys=None):
    """对操作者（或滑块）给定的 z,u,v 做稳健兑现核算。"""
    by_key = {star['key']: star for star in analysis['stars']}
    scope = scope_keys or analysis['decision']['scope_keys'] or ALL_KEYS
    z = float(settings['z']); u = float(settings['u']); v = float(settings['v'])
    if not (Z_BOUNDS[0] - EPS <= z <= Z_BOUNDS[1] + EPS
            and SLOPE_BOUNDS[0] - EPS <= u <= SLOPE_BOUNDS[1] + EPS
            and SLOPE_BOUNDS[0] - EPS <= v <= SLOPE_BOUNDS[1] + EPS):
        raise ValueError('设置超出合法域：z∈[0,4]，u、v∈[−1,1]')
    theta = [min(Z_BOUNDS[1], max(Z_BOUNDS[0], z)),
             min(SLOPE_BOUNDS[1], max(SLOPE_BOUNDS[0], u)),
             min(SLOPE_BOUNDS[1], max(SLOPE_BOUNDS[0], v))]
    usable = [k for k in scope if by_key.get(k, {}).get('calibration_ok')]
    worst, per_star = robust_worst_distance(theta, usable, by_key) if usable else (None, {})
    return {
        'settings': _settings(theta), 'scope_keys': scope,
        'worst_distance': round(worst, 6) if worst is not None else None,
        'lockable': worst is not None and worst <= CLEARANCE + 1e-7,
        'per_star': {k: {'axis': round(v['axis'], 5),
                         'worst_distance': round(v['worst'], 5) if v['worst'] is not None else None,
                         'clear': v['clear']} for k, v in per_star.items()},
    }


# ---------------------------------------------------------------- 回片联合验片

def _scalar_axis_domain(card):
    """该归一位置在合法平面盒下 p=z+nx u+ny v 的取值范围。"""
    nx, ny = card['nx'], card['ny']
    lo = Z_BOUNDS[0] + min(SLOPE_BOUNDS[0] * nx, SLOPE_BOUNDS[1] * nx) \
        + min(SLOPE_BOUNDS[0] * ny, SLOPE_BOUNDS[1] * ny)
    hi = Z_BOUNDS[1] + max(SLOPE_BOUNDS[0] * nx, SLOPE_BOUNDS[1] * nx) \
        + max(SLOPE_BOUNDS[0] * ny, SLOPE_BOUNDS[1] * ny)
    return lo, hi


def build_return_branches(star, reading):
    """把一颗星的原标定 f 允许集与回片 W 带组合成若干 (f,d,轴位) 解释分支。

    每个分支对应 p = f + s·d（s=±1），d 落在回片 W 反推带内，
    轴位区间为该分支下 p 的可达范围（再裁到该位置的合法平面轴位域）。
    """
    if not reading or not reading.get('valid'):
        return None, '回片该星缺有效 W'
    band = distance_band(reading.get('w'))
    if band is None:
        return None, '回片 W 超出标定律容差带可解释范围'
    d_lo, d_hi = band
    card = CARD_BY_KEY[star['key']]
    p_lo, p_hi = _scalar_axis_domain(card)
    branches = []
    for f_lo, f_hi in star['f_allowed']:
        for sign in (1.0, -1.0):
            if sign > 0:  # p = f + d
                axis_lo, axis_hi = f_lo + d_lo, f_hi + d_hi
            else:        # p = f - d
                axis_lo, axis_hi = f_lo - d_hi, f_hi - d_lo
            axis_lo = max(axis_lo, p_lo)
            axis_hi = min(axis_hi, p_hi)
            if axis_hi < axis_lo - EPS:
                continue
            branches.append({
                'key': star['key'], 'sign': '+' if sign > 0 else '-',
                'f_range': [round(f_lo, 6), round(f_hi, 6)],
                'd_range': [round(d_lo, 6), round(d_hi, 6)],
                'axis_range': [round(axis_lo, 6), round(axis_hi, 6)],
            })
    if not branches:
        return None, '原标定 f 集与回片 W 带无交集'
    return branches, None


def _combo_classify(combo, scope_keys):
    """判断一组分支组合（对应一个联合平面可行域）对原签范围的兑现情况。

    分支中 d=|p−f| 正是该解释下的实际离焦量；清晰限 0.5。
    status: fulfill=组内所有解释都兑现；break=所有解释都违背；mixed=两者皆有。
    """
    by_key = {branch['key']: branch for branch in combo}
    guaranteed = True
    possible = True
    straddle = []
    for key in scope_keys:
        branch = by_key[key]
        d_lo, d_hi = branch['d_range']
        if d_hi > CLEARANCE + 1e-7:
            guaranteed = False
        if d_lo > CLEARANCE + 1e-7:
            possible = False
        if d_lo <= CLEARANCE + 1e-7 < d_hi:
            straddle.append(key)
    if guaranteed:
        status = VERDICT_CONFIRMED  # 该组合内每个解释都兑现
    elif not possible:
        status = VERDICT_REJECTED   # 该组合内没有任何兑现解释
    else:
        status = VERDICT_PENDING    # 同组内既有兑现也有违背
    return status, straddle


def verify_return(order, field):
    """用回片五颗 W + 原标定枚举全部相容平面并给出验片结论。

    返回 {verdict, ...}；verdict ∈ confirmed/pending/rejected/no-order。
    """
    analysis = order.get('analysis') or {}
    decision = analysis.get('decision') or {}
    scope_keys = decision.get('scope_keys') or []
    order_status = decision.get('status')

    readings = read_frame(field)
    reading_rows = [readings[card['key']] for card in CARD]

    invalid = [{'key': r['key'], 'name': r['name'], 'reason': r['reason']}
               for r in reading_rows if not r['valid']]

    result = {
        'readings': readings,
        'invalid_stars': invalid,
        'scope_keys': scope_keys,
        'order_status': order_status,
        'preset_settings': order.get('adopted') or decision.get('settings'),
        'preset_used_as_evidence': False,
        'explanations': [], 'combos': [], 'grid': None,
        'verdict': None, 'verdict_label': None, 'headline': None,
        'reasons': [], 'stars_to_supplement': [],
    }

    if order_status == STATUS_HOLD or not scope_keys:
        result['verdict'] = VERDICT_NO_ORDER
        result['verdict_label'] = '无法验片：原观测没有可签承诺'
        result['headline'] = '原标定未形成可签的单，回片不能按原签验收'
        result['reasons'].append('请先补齐两张标定原片的必要星点读数并重新保存可签观测。')
        return result

    # 原标定中每颗星的 f 允许集
    stars_by_key = {star['key']: star for star in analysis.get('stars', [])}
    missing_cal = [key for key in ALL_KEYS if not stars_by_key.get(key, {}).get('calibration_ok')]

    # 回片缺读：原签范围内的星必须有有效回读；五颗整体缺失也列出
    if invalid:
        result['verdict'] = VERDICT_PENDING
        result['verdict_label'] = '回片待证：星点实读缺失'
        result['headline'] = '回片有星点未取得有效焦宽，需补拍后再验'
        result['stars_to_supplement'] = [item['key'] for item in invalid]
        result['reasons'].extend(f"{item['name']}：{item['reason']}" for item in invalid)
        return result

    # 构造每星分支
    branches_by_key = {}
    hard_impossible = []      # 回读有效，但与原标定 f 集/合法轴位域完全不相容
    missing_cal_branches = []  # 原标定本身没有可用 f 集
    detail_errors = []
    for card in CARD:
        key = card['key']
        star = stars_by_key.get(key)
        if star is None or not star.get('f_allowed'):
            missing_cal_branches.append(key)
            detail_errors.append(f"{card['name']} 缺少原标定允许轴位集")
            branches_by_key[key] = []
            continue
        branches, error = build_return_branches(star, readings[card['key']])
        if branches:
            branches_by_key[key] = branches
        else:
            hard_impossible.append(key)
            detail_errors.append(f"{card['name']}：{error}")
            branches_by_key[key] = []

    # 原签范围缺少原标定依据 -> 需要的原读不见，指明补星并先待证
    scope_missing_cal = [k for k in scope_keys if k in missing_cal_branches]
    if scope_missing_cal:
        result['reasons'].extend(detail_errors)
        result['verdict'] = VERDICT_PENDING
        result['verdict_label'] = '回片待证：原标定必要星点缺读'
        result['headline'] = '原标定中原签范围星点缺少两照共同标定，需补齐原读后再验'
        result['stars_to_supplement'] = scope_missing_cal
        return result

    # 原签范围出现硬不相容 -> 实照已排除所有合法实装 -> 退片
    scope_impossible = [k for k in scope_keys if k in hard_impossible]
    if scope_impossible:
        result['reasons'].extend(detail_errors)
        result['verdict'] = VERDICT_REJECTED
        result['verdict_label'] = '回片退片：排除所有合法实装'
        result['headline'] = '回片焦宽与原标定在合法平面域内无法共同解释原签星点'
        result['stars_to_supplement'] = scope_impossible
        result['reasons'].append('在 z∈[0,4]、u,v∈[−1,1] 内不存在满足这些星点的平探测面解释。')
        return result

    # 枚举约束星集：五颗都有完整分支时做五联同一平面枚举；否则用所有可用星，
    # 原签范围必在其中（上面已保证），范围外缺证只作警告。
    constraint_keys = [k for k in ALL_KEYS if branches_by_key.get(k)]
    full_five = len(constraint_keys) == len(ALL_KEYS)
    result['evidence_complete'] = full_five
    if not full_five:
        result['evidence_warnings'] = detail_errors
        result['reasons'].extend(f'范围外星点未参与联合枚举：{msg}' for msg in detail_errors)

    # ---- 枚举分支组合（每个组合是一组线性平面约束）----
    key_order = constraint_keys
    branch_lists = [branches_by_key.get(key, []) for key in key_order]
    total_combos = 1
    for branches in branch_lists:
        total_combos *= max(1, len(branches))

    combos_out = []
    feasible_combos = []
    capped = total_combos > 4096

    if not capped:
        for combo_id, combo_branches in enumerate(product(*branch_lists)):
            combo = list(combo_branches)
            a_rows, b_vals = [], []
            for branch in combo:
                lo, hi = branch['axis_range']
                nx, ny = CARD_BY_KEY[branch['key']]['nx'], CARD_BY_KEY[branch['key']]['ny']
                a_rows.append([1.0, nx, ny]); b_vals.append(hi)
                a_rows.append([-1.0, -nx, -ny]); b_vals.append(-lo)
            a_ub = np.asarray(a_rows, dtype=np.float64)
            b_ub = np.asarray(b_vals, dtype=np.float64)
            ok, theta = lp_feasible(a_ub, b_ub)
            cstatus, straddle = _combo_classify(combo, scope_keys)
            record = {'id': combo_id, 'feasible': ok, 'status': cstatus if ok else None,
                      'straddle_stars': straddle,
                      'branches': [{k: b[k] for k in ('key', 'sign', 'f_range', 'd_range', 'axis_range')}
                                   for b in combo]}
            if ok:
                feasible_combos.append((record, theta, combo))
                record['theta'] = _settings(theta)
                combos_out.append(record)
            else:
                combos_out.append(record)
    else:
        # 分支过多时退化为网格+区间相容扫描（保守），并记录
        result['reasons'].append('分支组合过多，采用稠密网格扫描枚举相容平面')

    # ---- 稠密网格补充枚举（用于给 UI 展示“所有解释”的分布与代表点）----
    grid = _grid_scan(branches_by_key, constraint_keys)
    result['grid'] = grid

    # ---- 汇总结论 ----
    if not feasible_combos and grid['compatible'] == 0:
        result['verdict'] = VERDICT_REJECTED
        result['verdict_label'] = '回片退片：排除所有合法实装'
        result['headline'] = '回片焦宽与原标定无法由任何合法平面共同解释'
        result['reasons'].append('在 z∈[0,4]、u,v∈[−1,1] 内，没有一张平探测面能同时满足参与枚举星点的焦宽带与原标定 f 集。')
        result['reasons'].append('请检查回片是否为同一张工卡、16 位原值是否正确导入，或实装是否超出本单合法域。')
        result['verdict'] = VERDICT_REJECTED
        return result

    statuses = [rec['status'] for rec, _, _ in feasible_combos]
    has_fulfill = any(s == VERDICT_CONFIRMED for s in statuses)
    has_break = any(s == VERDICT_REJECTED for s in statuses)
    has_mixed = any(s == VERDICT_PENDING for s in statuses)

    # 代表解释列表（每个可行组合一个平面代表 + 网格代表点）
    explanations = []
    for record, theta, combo in feasible_combos[:24]:
        explanations.append(_explain_plane(_settings(theta), combo, scope_keys))
    for point in grid['representatives'][:12]:
        if not any(_same_theta(e['theta'], point['theta']) for e in explanations):
            explanations.append(_explain_grid_point(point, branches_by_key, scope_keys))
    result['explanations'] = explanations
    result['feasible_combo_count'] = len(feasible_combos)
    result['combo_status_counts'] = {
        VERDICT_CONFIRMED: statuses.count(VERDICT_CONFIRMED),
        VERDICT_PENDING: statuses.count(VERDICT_PENDING),
        VERDICT_REJECTED: statuses.count(VERDICT_REJECTED),
    }

    # 若分支枚举被截断，网格结果仍可辅助分类
    if not feasible_combos:
        grid_verdicts = [p['fulfills'] for p in grid['representatives']]
        if all(grid_verdicts) and grid['compatible'] > 0:
            verdict = VERDICT_CONFIRMED
        elif not any(grid_verdicts):
            verdict = VERDICT_REJECTED
        else:
            verdict = VERDICT_PENDING
    elif has_fulfill and not has_break and not has_mixed:
        verdict = VERDICT_CONFIRMED
    elif not has_fulfill and not has_mixed:
        verdict = VERDICT_REJECTED
    else:
        verdict = VERDICT_PENDING

    result['verdict'] = verdict
    _finalize_verdict_text(result, verdict, scope_keys, feasible_combos, grid, invalid)

    # 证据不全（范围外星点缺证）时，确认仅针对原签范围
    if not full_five and verdict == VERDICT_CONFIRMED:
        result['reasons'].append('注：五颗中部分星点证据不全，确认仅针对原签范围 '
                                 + '、'.join(SCOPE_LABELS.get(k, k) for k in scope_keys) + '。')
    return result


def _same_theta(a, b, tol=1e-3):
    return all(abs(a[k] - b[k]) <= tol for k in ('z', 'u', 'v'))


def _explain_plane(theta, combo, scope_keys):
    by_key = {b['key']: b for b in combo}
    stars = []
    for key in ALL_KEYS:
        branch = by_key.get(key)
        card = CARD_BY_KEY[key]
        p = theta['z'] + card['nx'] * theta['u'] + card['ny'] * theta['v']
        if branch:
            d_lo, d_hi = branch['d_range']
            clear = d_hi <= CLEARANCE + 1e-7 if key in scope_keys else None
            stars.append({'key': key, 'axis': round(p, 4), 'd_range': [d_lo, d_hi],
                          'f_range': branch['f_range'], 'sign': branch['sign'],
                          'clear_in_all': clear})
        else:
            stars.append({'key': key, 'axis': round(p, 4), 'd_range': None})
    scope_branches = [by_key[k] for k in scope_keys if k in by_key]
    fulfills = all(b['d_range'][1] <= CLEARANCE + 1e-7 for b in scope_branches)
    breaks = any(b['d_range'][0] > CLEARANCE + 1e-7 for b in scope_branches)
    status = VERDICT_CONFIRMED if fulfills else (VERDICT_REJECTED if breaks else VERDICT_PENDING)
    return {'theta': theta, 'source': 'branch-lp', 'status': status,
            'fulfills_promise': fulfills, 'stars': stars}


def _grid_scan(branches_by_key, keys=None, z_step=0.1, slope_step=0.1):
    """稠密网格扫描合法平面，按区间相容判定，统计相容点并取代表。"""
    keys = keys or ALL_KEYS
    zs = np.arange(Z_BOUNDS[0], Z_BOUNDS[1] + 1e-9, z_step)
    us = np.arange(SLOPE_BOUNDS[0], SLOPE_BOUNDS[1] + 1e-9, slope_step)
    vs = us
    total = 0
    compatible_points = []
    for z in zs:
        for u in us:
            for v in vs:
                total += 1
                ok = True
                detail = {}
                for key in keys:
                    card = CARD_BY_KEY[key]
                    branches = branches_by_key.get(key) or []
                    p = z + card['nx'] * u + card['ny'] * v
                    hit = next((b for b in branches
                                if b['axis_range'][0] - 1e-6 <= p <= b['axis_range'][1] + 1e-6), None)
                    if hit is None:
                        ok = False
                        break
                    detail[key] = hit
                if ok:
                    compatible_points.append((float(z), float(u), float(v), detail))
    representatives = []
    # 均匀取最多 12 个代表（首尾 + 等距）
    if compatible_points:
        idxs = np.linspace(0, len(compatible_points) - 1, min(12, len(compatible_points))).astype(int)
        for idx in idxs:
            z, u, v, detail = compatible_points[int(idx)]
            reps = []
            for key in keys:
                b = detail[key]
                reps.append({'key': key, 'd_range': b['d_range'], 'axis_range': b['axis_range']})
            representatives.append({'z': round(z, 4), 'u': round(u, 4), 'v': round(v, 4),
                                    'theta': {'z': round(z, 4), 'u': round(u, 4), 'v': round(v, 4)},
                                    'branches': reps})
    return {'step': {'z': z_step, 'u': slope_step, 'v': slope_step},
            'total': total, 'compatible': len(compatible_points),
            'representatives': representatives}


def _explain_grid_point(point, branches_by_key, scope_keys):
    theta = point['theta']
    stars = []
    for item in point['branches']:
        key = item['key']
        card = CARD_BY_KEY[key]
        p = theta['z'] + card['nx'] * theta['u'] + card['ny'] * theta['v']
        d_lo, d_hi = item['d_range']
        stars.append({'key': key, 'axis': round(p, 4), 'd_range': [d_lo, d_hi],
                      'clear_in_all': d_hi <= CLEARANCE + 1e-7 if key in scope_keys else None})
    scope_d = [item['d_range'] for item in point['branches'] if item['key'] in scope_keys]
    fulfills = all(d_hi <= CLEARANCE + 1e-7 for d_lo, d_hi in scope_d)
    breaks = any(d_lo > CLEARANCE + 1e-7 for d_lo, d_hi in scope_d)
    status = VERDICT_CONFIRMED if fulfills else (VERDICT_REJECTED if breaks else VERDICT_PENDING)
    return {'theta': theta, 'source': 'grid', 'status': status,
            'fulfills_promise': fulfills, 'stars': stars}


def _finalize_verdict_text(result, verdict, scope_keys, feasible_combos, grid, invalid):
    scope_text = '、'.join(SCOPE_LABELS.get(k, k) for k in scope_keys)
    counts = result.get('combo_status_counts', {})
    if verdict == VERDICT_CONFIRMED:
        result['verdict_label'] = '回片确认：每个仍相容的装法都兑现原签'
        result['headline'] = f'回片验收通过：所有能解释五颗焦宽的合法平面，对【{scope_text}】都满足 ≤0.5 刻清楚限'
        result['reasons'].append(
            f"共枚举 {result.get('feasible_combo_count', grid['compatible'])} 组相容平面解释"
            f"（组合判定：兑现 {counts.get(VERDICT_CONFIRMED, 0)}、待证 {counts.get(VERDICT_PENDING, 0)}、违背 {counts.get(VERDICT_REJECTED, 0)}）。")
        result['reasons'].append('回片实位与预设设置的偏差已被联合枚举吸收；原标定轴位与计划设置未作为证据。')
    elif verdict == VERDICT_REJECTED:
        result['verdict_label'] = '回片退片：只剩违背本单承诺的解释'
        result['headline'] = f'回片退片：所有相容装法都不能兑现原签【{scope_text}】'
        bad_stars = set()
        for rec, _, combo in feasible_combos:
            for b in combo:
                if b['key'] in scope_keys and b['d_range'][0] > CLEARANCE + 1e-7:
                    bad_stars.add(b['key'])
        result['stars_to_supplement'] = sorted(bad_stars)
        result['reasons'].append('至少在原签范围的这些星上，全部相容解释的离焦量都 > 0.5 刻：'
                                 + '、'.join(CARD_BY_KEY[k]['name'] for k in sorted(bad_stars))
                                 if bad_stars else
                                 '所有相容解释均不满足原签清楚限。')
    else:
        result['verdict_label'] = '回片待证：相容装法中既有兑现也有不能兑现'
        result['headline'] = f'回片暂不确认：存在能兑现与不能兑现【{scope_text}】的不同合法装法'
        ambiguous = set()
        for rec, _, combo in feasible_combos:
            for key in rec.get('straddle_stars', []):
                ambiguous.add(key)
        result['stars_to_supplement'] = sorted(ambiguous)
        result['reasons'].append('分歧集中在星点：' + ('、'.join(CARD_BY_KEY[k]['name'] for k in sorted(ambiguous)) or '原签范围')
                                 + '；其焦宽带跨过 0.5 刻清楚限，需补拍/补读或收窄标定后再验。')
        result['reasons'].append('按本台规则先待证，不出确认结论。')
