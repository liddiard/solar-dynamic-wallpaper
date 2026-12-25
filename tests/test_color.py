"""Regression tests for the hybrid sky grade."""

import unittest

import numpy as np

from color import (
    GAMUT_KNEE,
    P3_LUMA_WEIGHTS,
    REC709_TO_P3,
    decode_srgb,
    encode_srgb,
    restore_exr_chroma,
)


class HybridGradeTest(unittest.TestCase):
    def test_in_gamut_color_ratios_and_luminance(self) -> None:
        source = np.array([[0.26, 0.10, 0.29]], dtype=np.float32)
        agx = np.array([[0.30, 0.23, 0.32]], dtype=np.float32)
        full, fraction = restore_exr_chroma(source, agx, 1.0)
        half, _ = restore_exr_chroma(source, agx, 0.5)
        reference, _ = restore_exr_chroma(source, agx, 0.0)

        source_p3 = source @ REC709_TO_P3.T
        np.testing.assert_allclose(full / full[:, 1:2], source_p3 / source_p3[:, 1:2])
        np.testing.assert_allclose(full @ P3_LUMA_WEIGHTS, agx @ P3_LUMA_WEIGHTS)
        np.testing.assert_allclose(half, (agx + full) / 2)
        np.testing.assert_array_equal(reference, agx)
        self.assertEqual(fraction, 0.0)

    def test_compresses_both_gamut_limits_at_constant_luminance(self) -> None:
        # The first pixel would exceed P3 white, and the second has negative red.
        source = np.array([[4.0, 0.1, 0.1], [-0.5, 1.0, 0.3]], dtype=np.float32)
        agx = np.array([[0.8, 0.8, 0.8], [0.35, 0.35, 0.35]], dtype=np.float32)
        full, fraction = restore_exr_chroma(source, agx, 1.0)

        self.assertEqual(fraction, 1.0)
        self.assertTrue(np.all((0 < full) & (full < 1)))
        np.testing.assert_allclose(
            full @ P3_LUMA_WEIGHTS, agx @ P3_LUMA_WEIGHTS, atol=1e-7
        )

    def test_shoulder_joins_smoothly_and_keeps_highlight_separation(self) -> None:
        reach = np.array([GAMUT_KNEE - 0.001, GAMUT_KNEE, GAMUT_KNEE + 0.001, 1, 3])
        # Create a linear P3 ramp at luminance 0.5 whose red channel reaches the
        # upper gamut boundary at reach=1. Lower channels remain in range there.
        red_weight = P3_LUMA_WEIGHTS[0]
        direction = np.array(
            [1, -red_weight / (1 - red_weight), -red_weight / (1 - red_weight)]
        )
        desired = 0.5 + 0.5 * reach[:, None] * direction
        source = desired @ np.linalg.inv(REC709_TO_P3.T)
        reference = np.full(source.shape, 0.5)
        restored, _ = restore_exr_chroma(source, reference, 1.0)

        red = restored[:, 0]
        np.testing.assert_allclose(red[:2], desired[:2, 0], atol=1e-7)
        self.assertAlmostEqual(red[1] - red[0], red[2] - red[1], delta=6e-6)
        self.assertTrue(np.all(np.diff(red) > 0))
        self.assertLess(red[-1], 1)

    def test_near_black_source_and_reference_endpoints_fall_back_to_agx(self) -> None:
        source = np.array([[0, 1e-10, 0], [0.3, 0.4, 0.1], [0.1, 0.2, 0.3]])
        agx = np.array([[0.001, 0.002, 0.003], [0.0] * 3, [1.0] * 3])
        full, fraction = restore_exr_chroma(source, agx, 1.0)
        np.testing.assert_array_equal(full, agx)
        self.assertEqual(fraction, 0.0)

    def test_transfer_functions_round_trip_all_png_codes(self) -> None:
        codes = np.arange(65536, dtype=np.float32)
        np.testing.assert_array_equal(
            np.rint(encode_srgb(decode_srgb(codes / 65535)) * 65535), codes
        )
