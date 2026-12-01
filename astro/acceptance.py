"""双针孔星验收：把同一教具、同一曝光增益的开口照与挡片照合到一张验收单。

背景
----
A、B 两针孔在普通原片上挨得太近，一个孔径同时收进两颗星的净光，单靠开口照
无法分开。教具另拍挡片照：

* 开口照（``open``）：孔径读 A+B。
* A 口挡片照（``mask_a``）：A 是本星，全收；B 的邻光穿挡片一次，按单次漏光
  比例 ``f`` 进来，读数 = A + f·B。
* B 口挡片照（``mask_b``）：B 是本星，全收；A 的邻光沿折返路穿同一挡片两次，
  同一夹具的实际单次漏光比例相同，两次按同比例连乘，读数 = f²·A + B。

随台卡只给出实际单次漏光比例所在的两段（含边界），挡片档位记号已磨掉：

    低段 0.00 – 0.10，或高段 0.40 – 0.60。

每张原证沿用原孔径工具：同一孔径、同一圈本地天空，先逐像素扣天空，再把扣完
的净光读数交给本模块。模块只在上述两段内寻找能**共同解释全部在拍原证**的
``(A, B, f)``，按段与相邻关系成组保留候选，绝不只让单张各自通过就签单。
"""

from math import sqrt

# 随台卡登记的两段实际单次漏光比例，端点都含在内。
LEAK_BANDS = ((0.00, 0.10), (0.40, 0.60))
# 段内扫描步长：0.05%。两段边界均为步长整数倍，端点必被取到。
GRID_STEP = 0.0005
# 残差联合判定阈值（以各读数自身的净光不确定度为 1 个单位）：
# CHI_LIMIT 划出候选组的置信区间；BEST_FIT_LIMIT 要求最佳拟合本身统计上成立，
# 否则该段只是“勉强塞进 3σ 包络”的伪解释。
CHI_LIMIT = 9.0
BEST_FIT_LIMIT = 3.0
# 候选组要算作一段连续解释，至少需要覆盖这么多个扫描步。
MIN_CLUSTER_WIDTH = 2
# 组内两颗净星光允许的最大相对漂移：欠定情形（只有一张挡片照）的连续族会
# 随 f 滑过整段、星光漂移达数十个百分点；拟合良好的候选组只漂移几个百分点。
MAX_STAR_DRIFT_REL = 0.08
# 同时给出不确定度倍数兜底，避免净光很小时相对漂移被噪声放大。
MAX_STAR_DRIFT_SIGMA = 4.0


def _grid():
    """生成两段内（含边界）的全部漏光比例扫描点。"""
    points = []
    for low, high in LEAK_BANDS:
        count = round((high - low) / GRID_STEP)
        points.extend(round(low + index * GRID_STEP, 6) for index in range(count + 1))
    return points


def _pair_for(leak, readings):
    """给定漏光比例 f，用在拍原证解两颗净星光 (A, B)。

    方程组按在拍照片线性联立，最小二乘求解；系数矩阵满秩时给定 f 才有唯一
    (A, B)。满秩条件：有开口照且至少有一张挡片照，或 A、B 两张挡片照都在拍。
    注意两张挡片照只有两条方程、却有 (A, B, f) 三个未知量，f 仍可整段滑动，
    那种欠定会在后续候选组漂移检查里判为 ambiguous。
    """
    rows = []
    for reading in readings:
        role = reading['role']
        if role == 'open':
            rows.append((1.0, 1.0, reading['net']))
        elif role == 'mask_a':
            rows.append((1.0, leak, reading['net']))
        elif role == 'mask_b':
            rows.append((leak * leak, 1.0, reading['net']))
    # 法方程 XᵀX · [A, B] = Xᵀy
    sxx = sum(row[0] * row[0] for row in rows)
    sxy = sum(row[0] * row[1] for row in rows)
    syy = sum(row[1] * row[1] for row in rows)
    sx = sum(row[0] * row[2] for row in rows)
    sy = sum(row[1] * row[2] for row in rows)
    determinant = sxx * syy - sxy * sxy
    if determinant <= 1e-12:
        return None
    star_a = (syy * sx - sxy * sy) / determinant
    star_b = (sxx * sy - sxy * sx) / determinant
    return star_a, star_b


def _predict(role, leak, star_a, star_b):
    if role == 'open':
        return star_a + star_b
    if role == 'mask_a':
        return star_a + leak * star_b
    return leak * leak * star_a + star_b


def _chi_square(readings, leak, star_a, star_b):
    total = 0.0
    for reading in readings:
        expected = _predict(reading['role'], leak, star_a, star_b)
        sigma = reading['sigma']
        total += ((reading['net'] - expected) / sigma) ** 2
    return total


def _band_of(leak):
    for index, (low, high) in enumerate(LEAK_BANDS):
        if low - 1e-12 <= leak <= high + 1e-12:
            return index
    return None


def _cluster(good, band_index):
    """把同一漏光段内相邻的可解释扫描点聚成候选组。"""
    points = sorted((item for item in good if _band_of(item['leak']) == band_index),
                    key=lambda item: item['leak'])
    clusters = []
    current = []
    for item in points:
        if current and abs(item['leak'] - current[-1]['leak']) - GRID_STEP > 1e-9:
            clusters.append(current)
            current = []
        current.append(item)
    if current:
        clusters.append(current)
    return clusters


def _summarize(cluster):
    leaks = [item['leak'] for item in cluster]
    a_values = [item['star_a'] for item in cluster]
    b_values = [item['star_b'] for item in cluster]
    chi_values = [item['chi2'] for item in cluster]
    best = min(cluster, key=lambda item: item['chi2'])
    return {
        'band': _band_of(best['leak']),
        'leak_min': min(leaks), 'leak_max': max(leaks),
        'leak_best': best['leak'], 'chi2_best': best['chi2'],
        'star_a_best': best['star_a'], 'star_b_best': best['star_b'],
        'star_a_min': min(a_values), 'star_a_max': max(a_values),
        'star_b_min': min(b_values), 'star_b_max': max(b_values),
        'points': len(cluster), 'chi2_max': max(chi_values),
    }


def _is_unique(group, readings):
    """候选组是否唯一锁定两颗净星光。

    一个在残差阈值内彼此相邻的扫描点集合是**同一个**候选组（最佳拟合及其
    置信区间），不是多组候选。判定关键是两颗星的解在组内是否稳定：

    * 只有一张挡片照的欠定结构，f 在整段内滑动都能拟合，两颗星解的相对漂移
      可达数十到上百个百分点 —— 说不准，不唯一。
    * 两张及以上相互独立的原证把 (A, B, f) 约束住，组内星光只漂移几个百分点。
    """
    sigma_scale = sqrt(sum(reading['sigma'] ** 2 for reading in readings) / len(readings))
    if (group['star_a_max'] - group['star_a_min']) / abs(group['star_a_best']) > MAX_STAR_DRIFT_REL:
        if group['star_a_max'] - group['star_a_min'] > MAX_STAR_DRIFT_SIGMA * sigma_scale:
            return False
    if (group['star_b_max'] - group['star_b_min']) / abs(group['star_b_best']) > MAX_STAR_DRIFT_REL:
        if group['star_b_max'] - group['star_b_min'] > MAX_STAR_DRIFT_SIGMA * sigma_scale:
            return False
    return True


def analyze(readings):
    """联立全部在拍原证，返回双针孔验收分析结果。

    参数
    ----
    readings: 列表，每项为 ``{'role', 'net', 'sigma', 'photo_id'}``，
        role 取 ``open`` / ``mask_a`` / ``mask_b``；只放拍清且通过孔径检查
        （在画幅内、未饱和、天空采样足、扣天空后净光为正）的原证，漏拍口不放。

    返回
    ----
    dict，含每张原证的角色与读数、按段成组的候选 ``(A, B, f)``、判定状态。
    状态：

    * ``insufficient``：在拍原证不足，结构上就无法共同解释，整件下班。
    * ``rejected``：两张段内都找不到能同时解释全部原证的候选，不签单。
    * ``ambiguous``：存在候选但不止一组/连续族，两颗各多少说不准，下班。
    * ``confirmed``：唯一候选组同时解释全部原证，可确证两颗净星光。
    """
    roles = {reading['role'] for reading in readings}
    evidence = [
        {
            'photo_id': reading['photo_id'], 'role': reading['role'],
            'net': reading['net'], 'sigma': reading['sigma'],
            'predicted': None, 'residual_sigma': None,
        }
        for reading in readings
    ]
    base = {
        'leak_bands': [{'min': low, 'max': high} for low, high in LEAK_BANDS],
        'evidence': evidence, 'groups': [], 'status': 'insufficient',
        'decision': '在拍原证不足：需要开口照且至少一张挡片照，或 A、B 两张挡片照，才能共同解释两颗净星光。',
        'candidate': None,
    }
    rankable = [reading for reading in readings if reading['net'] > 0 and reading['sigma'] > 0]
    if len(rankable) != len(readings) or len(readings) < 2:
        return base
    if not (roles <= {'open', 'mask_a', 'mask_b'}) or len(roles) != len(readings):
        return base
    if not ({'open', 'mask_a'} <= roles or {'open', 'mask_b'} <= roles
            or {'mask_a', 'mask_b'} <= roles):
        return base

    good = []
    for leak in _grid():
        pair = _pair_for(leak, readings)
        if pair is None:
            continue
        star_a, star_b = pair
        if star_a <= 0 or star_b <= 0:
            continue
        chi2 = _chi_square(readings, leak, star_a, star_b)
        if chi2 <= CHI_LIMIT:
            good.append({'leak': leak, 'star_a': star_a, 'star_b': star_b, 'chi2': chi2})

    if not good:
        base['status'] = 'rejected'
        base['decision'] = ('两段漏光比例内都没有能同时解释全部在拍原证的 (A, B, f)；'
                            '各张即使分别可读，挡片与两颗星也合不起来，不签单。')
        return base

    groups = []
    for band_index, _band in enumerate(LEAK_BANDS):
        for cluster in _cluster(good, band_index):
            if len(cluster) < MIN_CLUSTER_WIDTH + 1:
                continue
            summary = _summarize(cluster)
            if summary['chi2_best'] > BEST_FIT_LIMIT:
                continue
            groups.append(summary)

    if not groups:
        base['status'] = 'rejected'
        base['decision'] = '可解释点均为孤立扫描点，不构成稳定候选组，不签单。'
        return base

    unique_groups = [group for group in groups if _is_unique(group, readings)]
    base['groups'] = groups
    if len(groups) == 1 and unique_groups:
        group = unique_groups[0]
        candidate = {
            'leak': group['leak_best'], 'leak_min': group['leak_min'], 'leak_max': group['leak_max'],
            'star_a': group['star_a_best'], 'star_b': group['star_b_best'],
            'star_a_range': [group['star_a_min'], group['star_a_max']],
            'star_b_range': [group['star_b_min'], group['star_b_max']],
            'chi2': group['chi2_best'],
        }
        for item in evidence:
            expected = _predict(item['role'], candidate['leak'], candidate['star_a'], candidate['star_b'])
            item['predicted'] = expected
            item['residual_sigma'] = (item['net'] - expected) / item['sigma']
        base['status'] = 'confirmed'
        base['candidate'] = candidate
        base['decision'] = ('唯一候选组在随台卡登记的漏光段内共同解释全部在拍原证，'
                            '两颗净星光确证，可签验收单。')
        return base

    if len(unique_groups) == 1:
        base['status'] = 'ambiguous'
        base['decision'] = ('虽有一组唯一解，但另一漏光段还存在可解释的连续族，真实档位无法分辨；'
                            '原照说不准两颗各多少，保持原封交下班，不签单。')
    else:
        base['status'] = 'ambiguous'
        base['decision'] = ('存在多个能共同解释原证的候选组/连续族，两颗净星光不能唯一确定；'
                            '保持原封交下班，或本班开封另拍完全分照核验，不签单。')
    return base


def verify_opened(analysis, separated):
    """开封后独立分照的核验：两颗回片值必须对上**同一个**原候选。

    separated: 两项，分别为 A、B 的 ``{'net', 'sigma'}``（同一孔径工具、
        同曝光增益、各自扣天空）。两个值都落在原唯一候选组的对应区间内
        （按各自不确定度放宽）才算通过；A 对一组、B 对另一组不允许。
    """
    if analysis['status'] != 'confirmed' or analysis['candidate'] is None:
        return {'passed': False, 'reason': '原封分析未得到唯一候选，无法核验开封分照。', 'stars': []}
    candidate = analysis['candidate']
    rows = []
    passed = True
    for key, net_key, range_key in (('A', 'star_a', 'star_a_range'), ('B', 'star_b', 'star_b_range')):
        reading = separated.get(key)
        if reading is None or reading['net'] <= 0 or reading['sigma'] <= 0:
            rows.append({'star': key, 'net': None, 'matched': False, 'reason': '缺少有效分照净光'} )
            passed = False
            continue
        low, high = candidate[range_key]
        sigma = reading['sigma']
        matched = low - 2.0 * sigma <= reading['net'] <= high + 2.0 * sigma
        rows.append({
            'star': key, 'net': reading['net'], 'sigma': reading['sigma'],
            'candidate_value': candidate[net_key], 'candidate_range': [low, high],
            'matched': matched,
            'reason': None if matched else '回片值与原候选组不一致',
        })
        passed = passed and matched
    return {
        'passed': passed,
        'reason': None if passed else '两颗回片值未同时对上同一个原候选，不予确证。',
        'stars': rows,
    }
