"""Reference-only and legacy compatibility controls."""

from dataclasses import replace
import math
import unittest

import numpy as np
import pytest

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
        assert assessment.status == "evidence_available"
        assert [change.mode_number for change in assessment.mode_changes] == [1, 2]
        assert all(change.resolution_limited for change in assessment.mode_changes)
        assert assessment.to_dict()["reference_id"] == "synthetic-bars"
        assert len(assessment.to_dict()["shape_pairing"]["pairs"]) == 2
        assert not assessment.review_recommended

    def test_no_evidence_does_not_raise_review(self):
        empty = replace(self.fdd, modes=(), status="no_peaks_found")
        a = self.assess(modal_result=empty, review_threshold_pct=1)
        assert a.status == "insufficient_evidence"
        assert not a.review_recommended
        assert len(a.to_dict()["shape_pairing"]["unpaired_reference"]) == 2
        modes = (replace(self.fdd.modes[0], frequency_hz=3),)
        reduced = replace(self.fdd, modes=modes)
        assert self.assess(
            modal_result=reduced, relative_frequency_window=0.5, review_threshold_pct=1
        ).review_recommended
        unusable = replace(reduced, status="bad_data")
        assert not self.assess(
            modal_result=unusable, relative_frequency_window=0.5, review_threshold_pct=1
        ).review_recommended

    def test_mutual_exclusion_and_no_implicit_threshold(self):
        with pytest.raises(ValueError, match="mutually exclusive"):
            self.assess(structure=tm.Structure([1e5], [2e8]))
        with pytest.raises(ValueError, match="both"):
            self.assess(minimum_mac=None)
        for different in (
            replace(self.fdd, units=("mm", "mm")),
            replace(self.fdd, sampling_hz=64),
            replace(self.fdd, sample_count=2048),
        ):
            with pytest.raises(ValueError, match="metadata"):
                self.assess(modal_result=different)

    def test_frequency_only_reference_and_legacy_serialization(self):
        a = self.assess(relative_frequency_window=None, minimum_mac=None)
        assert len(a.mode_changes) == 2
        assert "shape_pairing" not in a.to_dict()
        b = health.assess(
            structure=tm.Structure([1e5], [2e8]),
            observations=self.observations,
            modal_result=self.fdd,
        )
        assert type(b) is health.HealthAssessment
        assert set(b.to_dict()) == {
            "structure_id",
            "status",
            "mode_changes",
            "modal_result",
            "review_recommended",
            "review_threshold_pct",
            "evidence_summary",
            "limitations",
        }
