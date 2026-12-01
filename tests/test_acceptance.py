"""双针孔验收求解器的单元测试。"""

import unittest

from astro import acceptance


def reading(role, net, sigma=40.0, photo_id=None):
    return {'role': role, 'net': float(net), 'sigma': sigma,
            'photo_id': photo_id or role}


def exact_readings(star_a, star_b, leak, roles=('open', 'mask_a', 'mask_b'), sigma=800.0):
    values = {
        'open': star_a + star_b,
        'mask_a': star_a + leak * star_b,
        'mask_b': leak * leak * star_a + star_b,
    }
    return [reading(role, values[role], sigma) for role in roles]


class SolverTests(unittest.TestCase):

    def test_low_band_exact_three_photos_confirmed(self):
        result = acceptance.analyze(exact_readings(9000, 6000, 0.07))
        self.assertEqual(result['status'], 'confirmed')
        candidate = result['candidate']
        self.assertAlmostEqual(candidate['leak'], 0.07, places=4)
        self.assertAlmostEqual(candidate['star_a'], 9000, delta=1e-6)
        self.assertAlmostEqual(candidate['star_b'], 6000, delta=1e-6)
        self.assertEqual(len(result['groups']), 1)
        for item in result['evidence']:
            self.assertIsNotNone(item['predicted'])
            self.assertAlmostEqual(item['residual_sigma'], 0.0, delta=1e-6)

    def test_high_band_exact_confirmed(self):
        result = acceptance.analyze(exact_readings(12000, 5000, 0.46))
        self.assertEqual(result['status'], 'confirmed')
        self.assertAlmostEqual(result['candidate']['leak'], 0.46, delta=0.0005)
        self.assertAlmostEqual(result['candidate']['star_a'], 12000, delta=1e-4)
        self.assertAlmostEqual(result['candidate']['star_b'], 5000, delta=1e-4)

    def test_band_boundaries_are_included(self):
        for leak in (0.0, 0.10, 0.40, 0.60):
            with self.subTest(leak=leak):
                result = acceptance.analyze(exact_readings(8000, 7000, leak))
                self.assertEqual(result['status'], 'confirmed')
                self.assertAlmostEqual(result['candidate']['leak'], leak, delta=0.0005)

    def test_one_mask_photo_is_ambiguous_family(self):
        # 只有开口照 + A 口挡片照：每张都能通过，但 f 在整段内滑动都有解。
        result = acceptance.analyze(exact_readings(9000, 6000, 0.07, roles=('open', 'mask_a')))
        self.assertEqual(result['status'], 'ambiguous')
        self.assertIsNone(result['candidate'])
        self.assertTrue(result['groups'])

    def test_missing_photos_structure_insufficient(self):
        result = acceptance.analyze([reading('open', 15000)])
        self.assertEqual(result['status'], 'insufficient')
        result = acceptance.analyze([])
        self.assertEqual(result['status'], 'insufficient')

    def test_two_mask_photos_without_open_remain_family(self):
        # 只有 A、B 两张挡片照：2 条方程、3 个未知量 (A,B,f)，f 可整段滑动，
        # 结构上欠定，必须按“说不准”下班处理，不能签单。
        result = acceptance.analyze(
            exact_readings(9000, 6000, 0.08, roles=('mask_a', 'mask_b')))
        self.assertEqual(result['status'], 'ambiguous')
        self.assertIsNone(result['candidate'])
        self.assertTrue(result['groups'])

    def test_inconsistent_photos_rejected(self):
        # 手工拼一组互相打架的读数：任何 f 都无法同时满足三张。
        readings = [reading('open', 10000), reading('mask_a', 12000),
                    reading('mask_b', 11000)]
        result = acceptance.analyze(readings)
        self.assertEqual(result['status'], 'rejected')
        self.assertEqual(result['groups'], [])

    def test_noise_around_truth_still_confirmed(self):
        star_a, star_b, leak = 9000, 6000, 0.46
        # 真值落在高段，加入 1σ 以内的现实噪声。
        readings = [
            reading('open', star_a + star_b + 18, 35),
            reading('mask_a', star_a + leak * star_b - 22, 35),
            reading('mask_b', leak * leak * star_a + star_b + 12, 35),
        ]
        result = acceptance.analyze(readings)
        self.assertEqual(result['status'], 'confirmed')
        candidate = result['candidate']
        self.assertAlmostEqual(candidate['leak'], leak, delta=0.005)
        self.assertAlmostEqual(candidate['star_a'], star_a, delta=200)
        self.assertAlmostEqual(candidate['star_b'], star_b, delta=200)

    def test_zero_leakage_mask_b_is_pure_b(self):
        # f=0 时 B 口挡片照就是 B 的纯净光，A 口照就是 A 的纯净光。
        result = acceptance.analyze(exact_readings(9000, 6000, 0.0))
        self.assertEqual(result['status'], 'confirmed')
        self.assertAlmostEqual(result['candidate']['leak'], 0.0, delta=1e-9)
        self.assertAlmostEqual(result['candidate']['star_a'], 9000, delta=1e-6)
        self.assertAlmostEqual(result['candidate']['star_b'], 6000, delta=1e-6)

    def test_duplicate_roles_rejected_as_insufficient(self):
        readings = [reading('open', 15000, photo_id='p1'),
                    reading('open', 15000, photo_id='p2')]
        self.assertEqual(acceptance.analyze(readings)['status'], 'insufficient')

    def test_nonpositive_reading_insufficient(self):
        readings = [reading('open', 15000), reading('mask_a', -5)]
        self.assertEqual(acceptance.analyze(readings)['status'], 'insufficient')


class OpenedVerificationTests(unittest.TestCase):

    def setUp(self):
        self.analysis = acceptance.analyze(exact_readings(9000, 6000, 0.07))
        self.assertEqual(self.analysis['status'], 'confirmed')

    def test_both_separated_match_same_candidate_passes(self):
        separated = {
            'A': {'net': 9002.0, 'sigma': 30.0},
            'B': {'net': 5995.0, 'sigma': 30.0},
        }
        verdict = acceptance.verify_opened(self.analysis, separated)
        self.assertTrue(verdict['passed'])
        self.assertTrue(all(row['matched'] for row in verdict['stars']))

    def test_mismatched_pair_cannot_sign(self):
        # A 对原候选，B 却对上另一套值：禁止签单。
        separated = {
            'A': {'net': 9000.0, 'sigma': 30.0},
            'B': {'net': 8200.0, 'sigma': 30.0},
        }
        verdict = acceptance.verify_opened(self.analysis, separated)
        self.assertFalse(verdict['passed'])
        self.assertFalse(verdict['stars'][1]['matched'])

    def test_missing_separated_photo_fails(self):
        verdict = acceptance.verify_opened(self.analysis, {'A': {'net': 9000.0, 'sigma': 30.0}})
        self.assertFalse(verdict['passed'])

    def test_verify_requires_confirmed_analysis(self):
        ambiguous = acceptance.analyze(
            exact_readings(9000, 6000, 0.07, roles=('open', 'mask_a')))
        verdict = acceptance.verify_opened(ambiguous, {
            'A': {'net': 9000.0, 'sigma': 30.0}, 'B': {'net': 6000.0, 'sigma': 30.0}})
        self.assertFalse(verdict['passed'])


if __name__ == '__main__':
    unittest.main()
