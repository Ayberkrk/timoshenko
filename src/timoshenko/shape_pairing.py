"""Opt-in shape-aware pairing of a modal reference with measured FDD modes."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import math
from typing import Literal

from ._shape_assignment import Candidate, assign_shapes
from .modal_reference import ModalReference
from .oma import FDDResult
from .structural import modal_assurance_criterion

UnpairedReason = Literal[
    "no_counterpart", "outside_frequency_window", "below_minimum_mac", "not_selected"
]


@dataclass(frozen=True)
class ShapePair:
    """Original reference solver index and observed result index (zero-based)."""

    reference_index: int
    observed_index: int
    mac: float
    relative_frequency_difference: float


@dataclass(frozen=True)
class UnpairedMode:
    index: int
    reason: UnpairedReason


@dataclass(frozen=True)
class ShapePairing:
    pairs: tuple[ShapePair, ...]
    unpaired_reference: tuple[UnpairedMode, ...]
    unpaired_observed: tuple[UnpairedMode, ...]


def _scaled(shape: tuple[complex, ...]) -> tuple[complex, ...]:
    if any(not math.isfinite(x.real) or not math.isfinite(x.imag) for x in shape):
        raise ValueError("shape components must be finite")
    scale = max((max(abs(x.real), abs(x.imag)) for x in shape), default=0.0)
    if scale == 0:
        raise ValueError("shape must have nonzero norm")
    return tuple(complex(x.real / scale, x.imag / scale) for x in shape)


def _frequency_bounds(hz: float, window: Fraction) -> tuple[float, float]:
    # Round each endpoint once in Hz. Normalizing the measured difference first
    # can send a representable endpoint such as 4.2 Hz outside a 4 Hz ±5% window.
    frequency = Fraction(hz)
    lower = float(frequency * (1 - window)) if window < 1 else 0.0
    try:
        upper = float(frequency * (1 + window))
    except OverflowError:
        upper = math.inf
    return lower, upper


def pair_modes_by_shape(
    reference: ModalReference,
    observed: FDDResult,
    *,
    relative_frequency_window: float,
    minimum_mac: float,
) -> ShapePairing:
    """Associate FDD shapes one-to-one using explicit inclusive cutoffs.

    Endpoints are rounded once to representable Hz values. The reported and
    tie-breaking difference remains abs(observed_hz - reference_hz) /
    reference_hz; an unrepresentable difference cannot be scored.
    The caller maps axes and supplies measurements on compatible scales and
    physical quantities. Ordering is aligned by channel ID; units are not
    converted. Totals prefer more MAC, then less relative frequency difference,
    then lower original reference indices in observed order. A mode without
    an admissible or chosen assignment is reported, never frequency-fallback.
    """
    if not isinstance(reference, ModalReference) or not reference.shapes:
        raise ValueError("shape pairing requires a ModalReference with shapes")
    if not isinstance(observed, FDDResult):
        raise TypeError("shape pairing requires an FDDResult")
    if not math.isfinite(relative_frequency_window) or relative_frequency_window < 0:
        raise ValueError("relative_frequency_window must be finite and nonnegative")
    if not math.isfinite(minimum_mac) or not 0 <= minimum_mac <= 1:
        raise ValueError("minimum_mac must be within [0, 1]")

    names = reference.channel_names
    units = dict(zip(observed.channel_ids, observed.units, strict=True))
    if len(units) != len(observed.channel_ids) or set(units) != set(names):
        raise ValueError("result channel IDs must match reference channels")
    if len(set(units.values())) != 1 or any(not unit.strip() for unit in units.values()):
        raise ValueError("result channels must share the same nonempty unit")
    reference_shapes = [_scaled(shape) for shape in reference.shapes]
    window = Fraction(float(relative_frequency_window))
    bounds = [_frequency_bounds(hz, window) for hz in reference.frequencies_hz]
    rows: list[list[Candidate | None]] = []
    ref_window = [False] * len(reference_shapes)
    obs_window = []
    for mode in observed.modes:
        if not math.isfinite(mode.frequency_hz) or mode.frequency_hz <= 0:
            raise ValueError("observed frequencies must be finite and positive")
        mode_units = dict(zip(mode.channel_ids, mode.units, strict=True))
        if len(mode_units) != len(mode.channel_ids) or mode_units != units:
            raise ValueError("per-mode channel IDs and units must match the FDD result")
        shapes = tuple(complex(a, b) for a, b in zip(mode.shape_real, mode.shape_imag, strict=True))
        if len(shapes) != len(mode.channel_ids):
            raise ValueError("each mode must have one complex component per channel")
        by_name = dict(zip(mode.channel_ids, shapes, strict=True))
        shape = _scaled(tuple(by_name[name] for name in names))
        row: list[Candidate | None] = []
        inside = False
        for j, (hz, ref_shape, (lower, upper)) in enumerate(
            zip(reference.frequencies_hz, reference_shapes, bounds, strict=True)
        ):
            delta = abs(mode.frequency_hz - hz) / hz
            if not lower <= mode.frequency_hz <= upper or not math.isfinite(delta):
                row.append(None)
                continue
            inside = ref_window[j] = True
            mac = modal_assurance_criterion(ref_shape, shape)
            row.append((mac, delta) if mac >= minimum_mac else None)
        rows.append(row)
        obs_window.append(inside)

    def reason(has_counterpart: bool, inside: bool, eligible: bool) -> UnpairedReason:
        if not has_counterpart:
            return "no_counterpart"
        if not inside:
            return "outside_frequency_window"
        if not eligible:
            return "below_minimum_mac"
        return "not_selected"

    indices = reference.source_mode_indices
    pairs: list[ShapePair] = []
    missing_observed: list[UnpairedMode] = []
    used: set[int] = set()
    for i, matched_col in enumerate(assign_shapes(rows, indices)):
        if matched_col is None:
            eligible = any(edge is not None for edge in rows[i])
            missing_observed.append(UnpairedMode(i, reason(True, obs_window[i], eligible)))
            continue
        candidate = rows[i][matched_col]
        assert candidate is not None
        used.add(matched_col)
        pairs.append(ShapePair(indices[matched_col], i, *candidate))

    missing_reference = (
        UnpairedMode(
            indices[j], reason(bool(rows), ref_window[j], any(row[j] is not None for row in rows))
        )
        for j in range(len(indices))
        if j not in used
    )
    return ShapePairing(
        tuple(sorted(pairs, key=lambda x: x.reference_index)),
        tuple(sorted(missing_reference, key=lambda x: x.index)),
        tuple(missing_observed),
    )
