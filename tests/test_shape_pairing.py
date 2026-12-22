"""Shape swaps, complex phases, no fallback and real Welch FDD."""

from dataclasses import replace
import math
import sys
import unittest

import numpy as np

from timoshenko.modal_reference import ModalReference
from timoshenko.multichannel import MultiChannelData
from timoshenko.oma import FDDMode, FDDResult, identify_fdd
from timoshenko.shape_pairing import pair_modes_by_shape


def fdd(*modes):
    return FDDResult(modes, 128.0, 2048, 0.125, 3, 1024, ("y", "x"), ("m", "m"))


def mode(hz, x, y):
    return FDDMode(hz, 1.0, 0, ("x", "y"), ("m", "m"), (x.real, y.real), (x.imag, y.imag), 1.0)


class TestShapePairing(unittest.TestCase):
    def test_swaps_close_modes_without_frequency_fallback(self):
        ref = ModalReference("base", (4, 4.1, 6), ("x", "y"), ((1, 0), (0, 1), (1, 1)), (2, 7, 12))
        obs = fdd(mode(4.02, 0, -2), mode(4.09, 1e308, 0), mode(7, 1, 1), mode(4, 1, 1))
        result = pair_modes_by_shape(ref, obs, relative_frequency_window=0.05, minimum_mac=0.99)
        self.assertEqual(
            [(p.reference_index, p.observed_index) for p in result.pairs], [(2, 1), (7, 0)]
        )
        self.assertEqual(
            [(m.index, m.reason) for m in result.unpaired_reference],
            [(12, "outside_frequency_window")],
        )
        self.assertEqual(
            [(m.index, m.reason) for m in result.unpaired_observed],
            [(2, "outside_frequency_window"), (3, "below_minimum_mac")],
        )

    def test_phase_inclusive_cutoffs_and_scaled_norm(self):
        ref = ModalReference("base", (4,), ("x", "y"), ((1e-320, 2e-320),))
        obs = fdd(mode(4.5, 1, 2j))
        mac = (
            pair_modes_by_shape(ref, obs, relative_frequency_window=0.125, minimum_mac=0)
            .pairs[0]
            .mac
        )
        self.assertAlmostEqual(mac, 0.68, places=12)
        self.assertEqual(
            len(
                pair_modes_by_shape(
                    ref, obs, relative_frequency_window=0.125, minimum_mac=mac
                ).pairs
            ),
            1,
        )

    def test_decimal_frequency_cutoff_and_adjacent_outside(self):
        ref = ModalReference("base", (4,), ("x", "y"), ((1, 0),))
        for boundary, outward in ((3.8, -math.inf), (4.2, math.inf)):
            with self.subTest(boundary=boundary):
                at = pair_modes_by_shape(
                    ref, fdd(mode(boundary, 1, 0)), relative_frequency_window=0.05, minimum_mac=1
                )
                self.assertEqual(len(at.pairs), 1)
                self.assertEqual(at.pairs[0].relative_frequency_difference, abs(boundary - 4) / 4)
                outside = pair_modes_by_shape(
                    ref,
                    fdd(mode(math.nextafter(boundary, outward), 1, 0)),
                    relative_frequency_window=0.05,
                    minimum_mac=1,
                )
                self.assertEqual(outside.pairs, ())
                self.assertEqual(outside.unpaired_observed[0].reason, "outside_frequency_window")

    def test_zero_and_extreme_frequency_windows(self):
        smallest = math.ulp(0.0)
        largest = sys.float_info.max
        for reference, observed, window, accepted in (
            (4.0, 4.0, 0.0, True),
            (4.0, math.nextafter(4.0, -math.inf), 0.0, False),
            (4.0, math.nextafter(4.0, math.inf), 0.0, False),
            (1e308, 1.5e292, math.nextafter(1.0, 0.0), True),
            (largest, largest, 1.0, True),
            (smallest, math.ldexp(1.0, -50), largest, False),
            (smallest, math.nextafter(math.ldexp(1.0, -50), 0.0), largest, True),
        ):
            with self.subTest(reference=reference, observed=observed, window=window):
                ref = ModalReference("base", (reference,), ("x", "y"), ((1, 0),))
                result = pair_modes_by_shape(
                    ref, fdd(mode(observed, 1, 0)), relative_frequency_window=window, minimum_mac=1
                )
                self.assertEqual(bool(result.pairs), accepted)

    def test_empty_and_bad_channel_metadata(self):
        ref = ModalReference("base", (4,), ("x", "y"), ((1, 0),))
        result = pair_modes_by_shape(ref, fdd(), relative_frequency_window=0.1, minimum_mac=0.5)
        self.assertEqual(result.unpaired_reference[0].reason, "no_counterpart")
        with self.assertRaisesRegex(ValueError, "per-mode"):
            pair_modes_by_shape(
                ref,
                fdd(replace(mode(4, 1, 0), units=("m", "s"))),
                relative_frequency_window=0.1,
                minimum_mac=0.5,
            )

        mixed = fdd(replace(mode(4, 1, 0), units=("m", "s")))
        mixed = replace(mixed, units=("s", "m"))
        with self.assertRaisesRegex(ValueError, "same nonempty unit"):
            pair_modes_by_shape(ref, mixed, relative_frequency_window=0.1, minimum_mac=0.5)

    def test_synthetic_welch_fdd(self):
        t = np.arange(4096) / 128
        values = np.column_stack((np.sin(2 * np.pi * 5 * t), np.sin(2 * np.pi * 4 * t)))
        observations = MultiChannelData(values, 128, ("y", "x"), ("m", "m"))
        modes = identify_fdd(observations, nperseg=1024, max_modes=2)
        ref = ModalReference("base", (4, 5), ("x", "y"), ((1, 0), (0, 1)))
        result = pair_modes_by_shape(ref, modes, relative_frequency_window=0.05, minimum_mac=0.99)
        self.assertEqual(len(result.pairs), 2)
        for pair in result.pairs:
            self.assertLessEqual(
                abs(modes.modes[pair.observed_index].frequency_hz - (4 + pair.reference_index)),
                0.125,
            )
