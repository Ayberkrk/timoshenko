"""Reference-only and legacy compatibility controls."""

from dataclasses import replace
import math
import unittest

import numpy as np

import timoshenko as tm
from timoshenko import health
from timoshenko.oma import identify_fdd


class ReferenceAssessmentTests(unittest.TestCase):
    def setUp(self):
        t = np.arange(4096) / 128
        data = np.column_stack((np.sin(2 * np.pi * 4 * t), np.sin(2 * np.pi * 5 * t)))
        self.observations = tm.MultiChannelData(data, 128, ("x", "y"), ("m", "m"))
        model = tm.StructuralModel(
            nodes=(tm.FrameNode(0, 0), tm.FrameNode(1, 0), tm.FrameNode(0, 1)),
            members=(
                tm.AxialMember(0, 1, (2 * math.pi * 4) ** 2, 1),
                tm.AxialMember(0, 2, (2 * math.pi * 5) ** 2, 1),
            ),
            restraints=((True, True, True), (False, True, True), (True, False, True)),
            nodal_lumped_masses_kg=(0, 1, 1),
        )
        self.reference = tm.ModalReference.from_modal_analysis(
            tm.analyze_modes(model, mode_count=2),
            reference_id="synthetic-bars",
            channel_names=("y", "x"),
            channel_to_dof={"x": (1, "ux"), "y": (2, "uy")},
        )
        self.fdd = identify_fdd(self.observations, nperseg=1024, max_modes=2)

    def assess(self, **options):
        arguments = {
            "reference": self.reference,
            "observations": self.observations,
            "modal_result": self.fdd,
            "relative_frequency_window": 0.05,
            "minimum_mac": 0.99,
        }
        arguments.update(options)
        return health.assess(**arguments)

    def test_end_to_end(self):
        assessment = self.assess(modal_result=None)
        self.assertEqual(assessment.status, "evidence_available")
        self.assertEqual([change.mode_number for change in assessment.mode_changes], [1, 2])
        self.assertTrue(all(change.resolution_limited for change in assessment.mode_changes))
        self.assertEqual(assessment.to_dict()["reference_id"], "synthetic-bars")
        self.assertEqual(len(assessment.to_dict()["shape_pairing"]["pairs"]), 2)
        self.assertFalse(assessment.review_recommended)

    def test_no_evidence_does_not_raise_review(self):
        empty = replace(self.fdd, modes=(), status="no_peaks_found")
        a = self.assess(modal_result=empty, review_threshold_pct=1)
        self.assertEqual(a.status, "insufficient_evidence")
        self.assertFalse(a.review_recommended)
        self.assertEqual(len(a.to_dict()["shape_pairing"]["unpaired_reference"]), 2)
        modes = (replace(self.fdd.modes[0], frequency_hz=3),)
        reduced = replace(self.fdd, modes=modes)
        self.assertTrue(
            self.assess(
                modal_result=reduced, relative_frequency_window=0.5, review_threshold_pct=1
            ).review_recommended
        )
        unusable = replace(reduced, status="bad_data")
        self.assertFalse(
            self.assess(
                modal_result=unusable, relative_frequency_window=0.5, review_threshold_pct=1
            ).review_recommended
        )

    def test_mutual_exclusion_and_no_implicit_threshold(self):
        with self.assertRaisesRegex(ValueError, "mutually exclusive"):
            self.assess(structure=tm.Structure([1e5], [2e8]))
        with self.assertRaisesRegex(ValueError, "both"):
            self.assess(minimum_mac=None)
        for different in (
            replace(self.fdd, units=("mm", "mm")),
            replace(self.fdd, sampling_hz=64),
            replace(self.fdd, sample_count=2048),
        ):
            with self.assertRaisesRegex(ValueError, "metadata"):
                self.assess(modal_result=different)

    def test_frequency_only_reference_and_legacy_serialization(self):
        a = self.assess(relative_frequency_window=None, minimum_mac=None)
        self.assertEqual(len(a.mode_changes), 2)
        self.assertNotIn("shape_pairing", a.to_dict())
        b = health.assess(
            structure=tm.Structure([1e5], [2e8]),
            observations=self.observations,
            modal_result=self.fdd,
        )
        self.assertIs(type(b), health.HealthAssessment)
        self.assertEqual(
            set(b.to_dict()),
            {
                "structure_id",
                "status",
                "mode_changes",
                "modal_result",
                "review_recommended",
                "review_threshold_pct",
                "evidence_summary",
                "limitations",
            },
        )
