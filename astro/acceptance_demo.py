"""双针孔星验收教具的确定性合成原证。

同一教具、同一曝光增益下生成四种原片：

* ``open``：开口照，A、B 两针孔的光一起进同一孔径。
* ``mask_a``：A 口挡片照，A 全收，B 穿挡片一次，按漏光比例 f 漏入。
* ``mask_b``：B 口挡片照，B 全收，A 沿折返路穿同一挡片两次（f²）。
* ``separated_a`` / ``separated_b``：开封后两针孔完全分开的独立分照。

所有原片使用相同的孔径几何、倾斜天空与像素噪声设置，定量读数均来自 16 位
线性数据，保证可直接走原孔径测光（先扣本地天空）。
"""

import numpy as np

WIDTH, HEIGHT = 520, 460
# 两颗针孔的真实位置：相距 15 像素，落在同一个半径 22 的孔径内。
STAR_A = dict(x=250.0, y=226.0)
STAR_B = dict(x=263.0, y=233.0)
# 混合照共用的孔径与天空环。
MIXED_APERTURE = dict(x=256.0, y=230.0, radius=22, inner=34, outer=58)
# 开封后独立分照的孔径（沿用同一半径与天空环宽度，中心各对一颗）。
SEPARATED_RADIUS = 22
SEPARATED_INNER = 34
SEPARATED_OUTER = 58
GAIN_LABEL = 'ISO400 · 120s · 同增益'
SIGMA_PSF = 2.8
SKY_BASE = 520.0


def _sky(rng, xx, yy):
    gradient = 0.9 * xx + 0.6 * yy + 0.0008 * (xx - WIDTH / 2) ** 2
    return SKY_BASE + gradient + rng.normal(0, 11, xx.shape)


def _star(xx, yy, x, y, flux):
    distance = (xx - x) ** 2 + (yy - y) ** 2
    return flux / (2 * np.pi * SIGMA_PSF ** 2) * np.exp(-distance / (2 * SIGMA_PSF ** 2))


def _frame(rng, components):
    yy, xx = np.mgrid[:HEIGHT, :WIDTH]
    field = _sky(rng, xx, yy)
    for x, y, flux in components:
        if flux > 0:
            field += _star(xx, yy, x, y, flux)
    return np.rint(field).clip(0, 65535).astype(np.uint16)


def fixture(star_a=92000.0, star_b=64000.0, leak=0.07, seed=20241201):
    """生成一组确定性的双针孔原证。

    返回 ``(photos, geometry)``：photos 为 role -> 16 位灰度图；geometry 为
    混合照与分照的孔径几何。默认真值落在低漏光段（0.07）。
    """
    rng = np.random.default_rng(seed)
    a_xy = (STAR_A['x'], STAR_A['y'], star_a)
    b_xy = (STAR_B['x'], STAR_B['y'], star_b)
    photos = {
        # 开口照：A+B 全收。
        'open': _frame(rng, [a_xy, b_xy]),
        # A 口：A 全收，B 只漏 f。
        'mask_a': _frame(rng, [(STAR_A['x'], STAR_A['y'], star_a),
                               (STAR_B['x'], STAR_B['y'], leak * star_b)]),
        # B 口：B 全收，A 折返两次，漏 f²。
        'mask_b': _frame(rng, [(STAR_A['x'], STAR_A['y'], leak * leak * star_a),
                               (STAR_B['x'], STAR_B['y'], star_b)]),
        # 开封后的独立分照：各自画面里只剩本星。
        'separated_a': _frame(rng, [a_xy]),
        'separated_b': _frame(rng, [b_xy]),
    }
    geometry = {
        'mixed': dict(MIXED_APERTURE),
        'separated': {
            'a': {'x': STAR_A['x'], 'y': STAR_A['y'], 'radius': SEPARATED_RADIUS,
                  'inner': SEPARATED_INNER, 'outer': SEPARATED_OUTER},
            'b': {'x': STAR_B['x'], 'y': STAR_B['y'], 'radius': SEPARATED_RADIUS,
                  'inner': SEPARATED_INNER, 'outer': SEPARATED_OUTER},
        },
        'gain': GAIN_LABEL,
        'truth': {'star_a': star_a, 'star_b': star_b, 'leak': leak},
    }
    return photos, geometry


# 合成教具的分照缓存：只有练习单据能在开封后按工卡“补拍”，按验收单 id 隔离。
DEMO_CACHE = {}


def cache_sheet(key, photos):
    DEMO_CACHE[key] = photos


def take_separated(key, star_key):
    """模拟开封后对指定针孔另拍的一张完全分照。"""
    photos = DEMO_CACHE.get(key)
    if photos is None:
        return None
    return photos[f'separated_{star_key}']
