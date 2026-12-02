"""五针孔教学卡的确定性 16 位合成原片。

生成器按本台 W 定义直接把像素净光分配到 r=2 孔径与四个 ±1 探针上，
使实读 W 精确落在工卡标定律给定值附近（整数量化误差 ≪ 0.001）。
既用于界面“五针孔练习卡”，也用于脚本化自检。所有图像都是 80×80 单幅
I;16 灰度，坐标从 0 起算，五个格心与工卡完全一致。
"""

import numpy as np

from . import focus

SKY_LEVEL = 900


def paint_card(targets, sky=SKY_LEVEL, size=focus.CARD_SIZE, saturate=None, dark=None,
               sky_noise=0.0, seed=7):
    """绘制一张工卡照。

    targets: {card_key: 目标 W}；未给出的星不画（保持天空）。
    saturate: {card_key: 'center'|...} 把该星中心像素写成 65535 制造饱和。
    dark: 集合，其中星点孔径净光为 0（净光不为正）。
    sky_noise: 若 >0，环外/全场加极小确定性噪声（自检默认 0）。
    """
    width, height = size
    rng = np.random.default_rng(seed)
    field = np.full((height, width), int(sky), dtype=np.uint16)
    if sky_noise:
        noise = rng.normal(0, sky_noise, field.shape)
        field = np.rint(field.astype(np.float64) + noise).clip(0, 65535).astype(np.uint16)

    saturate = saturate or {}
    dark = set(dark or [])
    # 非探针孔径像素的分配权重（中心最重，其次对角与 r=2 轴向）
    other_weights = {(0, 0): 5.0,
                     (1, 1): 1.0, (1, -1): 1.0, (-1, 1): 1.0, (-1, -1): 1.0,
                     (2, 0): 0.5, (-2, 0): 0.5, (0, 2): 0.5, (0, -2): 0.5}

    for index, card in enumerate(focus.CARD):
        key = card['key']
        if key not in targets:
            continue
        cx, cy = card['x'], card['y']
        if key in dark:
            continue  # 孔径像素保持天空 -> 净光 0

        w_target = float(targets[key])
        d_total = 20000 + 2500 * index  # 整颗孔径净光（整数 ADU 总量）
        n4_total = int(round(w_target * d_total))
        n4_total = max(0, min(n4_total, d_total - 1))

        # 四个探针均分 N4（余数逐点 +1），写成整数净光
        base, rem = divmod(n4_total, 4)
        probe_nets = [base + (1 if i < rem else 0) for i in range(4)]
        for (direction, dx, dy), net in zip(focus.PROBE_DIRS, probe_nets):
            x, y = cx + dx, cy + dy
            field[y, x] = np.uint16(min(65535, sky + net))

        # 其余 9 个孔径像素分配 R = D − N4
        remainder = d_total - n4_total
        weight_sum = sum(other_weights.values())
        raw = {off: remainder * weight / weight_sum for off, weight in other_weights.items()}
        assigned = {off: int(math_floor(value)) for off, value in raw.items()}
        leftover = remainder - sum(assigned.values())
        for off in sorted(raw, key=lambda o: raw[o] - assigned[o], reverse=True):
            if leftover <= 0:
                break
            assigned[off] += 1
            leftover -= 1
        for (dx, dy), net in assigned.items():
            x, y = cx + dx, cy + dy
            field[y, x] = np.uint16(min(65535, sky + int(net)))

        if key in saturate:
            sx, sy = cx, cy  # 中心像素饱和
            field[sy, sx] = np.uint16(65535)

    return field


def math_floor(value):
    import math
    return math.floor(value)


def w_for_plane(f_by_key, plane, axis):
    """按标定律由每星 f 与当前平面/轴位生成一张照的 W 目标。

    标定照中探测面平放、整帧实际轴位同为 axis（0 或 4）；
    回片则 plane=(z,u,v)，每星轴位 p=z+u nx+v ny。
    """
    z, u, v = plane
    targets = {}
    for card in focus.CARD:
        f = f_by_key[card['key']]
        if axis is None:
            p = z + card['nx'] * u + card['ny'] * v
        else:
            p = float(axis)
        targets[card['key']] = focus.CAL_BASE + focus.CAL_GAIN * (p - f) ** 2
    return targets


def scenario_calibration(plane=(2.0, 0.12, -0.08), f_override=None, seed=11):
    """生成一组标准成功场景的两张标定原片（轴位 0、4）。

    默认每颗针孔的最佳轴位就落在给定平面上（教学卡装得很平），
    因此任何稳健平面拟合都应判 sign-both。
    返回 (frame_a, frame_b, f_by_key, plane)。
    """
    z, u, v = plane
    f_by_key = {}
    for card in focus.CARD:
        f = z + card['nx'] * u + card['ny'] * v
        if f_override and card['key'] in f_override:
            f = f_override[card['key']]
        f_by_key[card['key']] = float(min(focus.F_MAX, max(focus.F_MIN, f)))
    targets_a = w_for_plane(f_by_key, plane, axis=0)
    targets_b = w_for_plane(f_by_key, plane, axis=4)
    frame_a = paint_card(targets_a, seed=seed)
    frame_b = paint_card(targets_b, seed=seed + 1)
    return frame_a, frame_b, f_by_key, plane
