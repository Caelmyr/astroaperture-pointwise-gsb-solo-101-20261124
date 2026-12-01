"""验收单存储与完整工作流的端到端测试。"""

import tempfile
import unittest
from pathlib import Path

from astro import acceptance_demo
from astro.acceptance_store import AcceptanceStore


class StoreWorkflowTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = AcceptanceStore(Path(self.temp.name))
        self.photos, self.geometry = acceptance_demo.fixture()
        gain = self.geometry['gain']
        self.sheet = self.store.create('教具 101-3', self.photos['open'],
                                       self.geometry['mixed'], gain, 'open.png', synthetic=True)
        self.key = self.sheet['id']
        acceptance_demo.cache_sheet(self.key, self.photos)
        self.gain = gain

    def tearDown(self):
        self.temp.cleanup()

    def _add(self, role, revision, center=None):
        return self.store.add_photo(self.key, revision, role, self.photos[role], self.gain, center)

    def test_open_photo_alone_is_insufficient_and_original_kept(self):
        sheet = self.store.open(self.key)
        self.assertEqual(sheet['fixture_state'], 'sealed')
        self.assertEqual(sheet['analysis']['status'], 'insufficient')
        # 原片原样落盘，重新解码与提交数据一致。
        self.assertTrue((Path(self.temp.name) / 'acceptance' / self.key / 'photos' / 'open.png').exists())
        open_photo = self.store.raster(self.key, 'open')
        self.assertEqual(open_photo.tobytes(), self.photos['open'].tobytes())

    def test_one_mask_photo_means_handoff_not_signoff(self):
        sheet = self._add('mask_a', self.sheet['revision'])
        self.assertEqual(sheet['analysis']['status'], 'ambiguous')
        self.assertIsNone(sheet['analysis']['candidate'])
        self.assertIsNone(sheet['verdict'])

    def test_missing_other_mask_still_hands_off(self):
        # A 口拍清、B 口漏拍留缺：不能因为开口+A 口各自可读就签单。
        sheet = self._add('mask_a', self.sheet['revision'])
        self.assertEqual(sheet['analysis']['status'], 'ambiguous')
        self.assertTrue(all(photo['role'] != 'mask_b' for photo in sheet['photos']))

    def test_full_sealed_sheet_confirms_candidate(self):
        sheet = self._add('mask_a', self.sheet['revision'])
        sheet = self._add('mask_b', sheet['revision'])
        self.assertEqual(sheet['analysis']['status'], 'confirmed')
        candidate = sheet['analysis']['candidate']
        truth = self.geometry['truth']
        self.assertAlmostEqual(candidate['leak'], truth['leak'], delta=0.01)
        self.assertAlmostEqual(candidate['star_a'], truth['star_a'], delta=2500)
        self.assertAlmostEqual(candidate['star_b'], truth['star_b'], delta=2500)
        # 每张原证都记录了角色、读数、模型预测与标准化残差，可重开复核。
        for evidence in sheet['analysis']['evidence']:
            self.assertIsNotNone(evidence['predicted'])
            self.assertIsNotNone(evidence['residual_sigma'])

    def test_cannot_upload_separated_before_actual_opening(self):
        sheet = self._add('mask_a', self.sheet['revision'])
        center = acceptance_demo.STAR_A
        with self.assertRaises(Exception):
            self.store.add_photo(self.key, sheet['revision'], 'separated_a',
                                 self.photos['separated_a'], self.gain, dict(center))
        # 夹具仍是原封。
        self.assertEqual(self.store.open(self.key)['fixture_state'], 'sealed')

    def test_opened_workflow_requires_same_candidate_for_both_stars(self):
        sheet = self._add('mask_a', self.sheet['revision'])
        sheet = self._add('mask_b', sheet['revision'])
        self.assertEqual(sheet['analysis']['status'], 'confirmed')
        sheet = self.store.mark_opened(self.key, sheet['revision'])
        self.assertEqual(sheet['fixture_state'], 'opened')
        self.assertIsNotNone(sheet['opened_at'])
        # A、B 分照各自扣天空，且必须同时对上同一个原候选。
        sheet = self.store.add_photo(self.key, sheet['revision'], 'separated_a',
                                     self.photos['separated_a'], self.gain,
                                     dict(acceptance_demo.STAR_A))
        # 只回一张分照时核验不通过（另一星留缺）。
        self.assertFalse(sheet['verdict']['passed'])
        sheet = self.store.add_photo(self.key, sheet['revision'], 'separated_b',
                                     self.photos['separated_b'], self.gain,
                                     dict(acceptance_demo.STAR_B))
        self.assertTrue(sheet['verdict']['passed'])
        self.assertTrue(all(row['matched'] for row in sheet['verdict']['stars']))

    def test_tampered_separated_photo_cannot_sign(self):
        sheet = self._add('mask_a', self.sheet['revision'])
        sheet = self._add('mask_b', sheet['revision'])
        sheet = self.store.mark_opened(self.key, sheet['revision'])
        sheet = self.store.add_photo(self.key, sheet['revision'], 'separated_a',
                                     self.photos['separated_a'], self.gain,
                                     dict(acceptance_demo.STAR_A))
        # B 口用对不上原候选的伪造分照：A 对、B 错，不许签。
        import numpy as np
        bogus = (self.photos['separated_b'].astype('float32') * 0.5).clip(0, 65535).astype('uint16')
        sheet = self.store.add_photo(self.key, sheet['revision'], 'separated_b',
                                     bogus, self.gain, dict(acceptance_demo.STAR_B))
        self.assertFalse(sheet['verdict']['passed'])

    def test_no_photo_replacement_and_sealed_photo_survives_opening(self):
        sheet = self._add('mask_a', self.sheet['revision'])
        with self.assertRaises(Exception):
            self._add('mask_a', sheet['revision'])
        sheet = self._add('mask_b', sheet['revision'])
        sheet = self.store.mark_opened(self.key, sheet['revision'])
        sheet = self.store.add_photo(self.key, sheet['revision'], 'separated_a',
                                     self.photos['separated_a'], self.gain,
                                     dict(acceptance_demo.STAR_A))
        # 封片照原文件仍在，没有被分照顶替。
        base = Path(self.temp.name) / 'acceptance' / self.key / 'photos'
        self.assertTrue((base / 'mask_a.png').exists())
        self.assertTrue((base / 'separated_a.png').exists())
        # 开封后不允许再补封片照。
        with self.assertRaises(Exception):
            self.store.add_photo(self.key, sheet['revision'], 'mask_b',
                                 self.photos['mask_b'], self.gain)

    def test_gain_mismatch_rejected(self):
        with self.assertRaises(Exception):
            self.store.add_photo(self.key, self.sheet['revision'], 'mask_a',
                                 self.photos['mask_a'], 'ISO800 · 60s')

    def test_refresh_recomputes_from_disk(self):
        sheet = self._add('mask_a', self.sheet['revision'])
        sheet = self._add('mask_b', sheet['revision'])
        refreshed = self.store.refresh(self.key)
        self.assertEqual(refreshed['analysis']['status'],
                         sheet['analysis']['status'])
        self.assertEqual(refreshed['revision'], sheet['revision'])


if __name__ == '__main__':
    unittest.main()
