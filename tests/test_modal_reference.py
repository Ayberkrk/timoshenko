"""Analytical oracle: two independent axial springs and unit point masses."""

from dataclasses import replace
import math
import unittest

import numpy as np
import pytest

from timoshenko.modal_reference import ModalReference
from timoshenko.structural import AxialMember, FrameNode, StructuralModel, analyze_modes


class ModalReferenceTests(unittest.TestCase):
    def setUp(self) -> None:
        model = StructuralModel(
            nodes=(FrameNode(0, 0), FrameNode(1, 0), FrameNode(0, 1)),
            members=(
                AxialMember(0, 1, (2 * math.pi * 4) ** 2, 1),
                AxialMember(0, 2, (2 * math.pi * 5) ** 2, 1),
            ),
            restraints=((True, True, True), (False, True, True), (True, False, True)),
            nodal_lumped_masses_kg=(0, 1, 1),
        )
        self.result = analyze_modes(model, mode_count=2)

    def project(self, result=None, **overrides):
        options = {
            "reference_id": "two-bars",
            "channel_names": ("y", "x"),
            "channel_to_dof": {"x": (1, "ux"), "y": (2, "uy")},
        }
        options.update(overrides)
        return ModalReference.from_modal_analysis(result or self.result, **options)

    def test_two_dof(self):
        reference = self.project()
        np.testing.assert_allclose(reference.frequencies_hz, (4, 5), atol=1e-12, rtol=0)
        np.testing.assert_allclose(np.abs(reference.shapes), ((0, 1), (1, 0)), atol=1e-12, rtol=0)
        assert reference.channel_names == ("y", "x")

    def test_preserves_selected_original_indices(self):
        result = replace(
            self.result,
            frequencies_hz=(0.0, 4.0, 5.0),
            mode_shapes=(self.result.mode_shapes[0], *self.result.mode_shapes),
        )
        assert self.project(result, mode_indices=(2, 1)).source_mode_indices == (2, 1)
        with pytest.raises(ValueError, match="positive"):
            self.project(result)

    def test_rejects_invalid_mapping(self):
        for mapping, message in (
            ({"x": (1, "ux")}, "cover exactly the named channels"),
            ({"x": (1, "ux"), "y": (-1, "uy")}, "nonnegative node and ux or uy"),
            ({"x": (1, "ux"), "y": (True, "uy")}, "nonnegative node and ux or uy"),
            ({"x": (1, "ux"), "y": (40, "uy")}, "not present in the planar shape"),
            ({"x": (1, "ux"), "y": (2, "rz")}, "nonnegative node and ux or uy"),
        ):
            with self.subTest(mapping=mapping), pytest.raises(ValueError, match=message):
                self.project(channel_to_dof=mapping)

    def test_rejects_unobservable_mode(self):
        with pytest.raises(ValueError, match="nonzero"):
            self.project(channel_names=("x",), channel_to_dof={"x": (1, "ux")})

    def test_frequencies_only(self):
        assert ModalReference("synthetic", (4.0,)).source_mode_indices == (0,)
