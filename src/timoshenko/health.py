"""Evidence-oriented modal health comparison."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from typing import overload

from .modal import ModalResult, identify, pair_modes
from .modal_reference import ModalReference
from .multichannel import MultiChannelData
from .oma import FDDResult, identify_fdd
from .sensors import SensorData
from .shape_pairing import ShapePairing, pair_modes_by_shape
from .structure import Structure


@dataclass(frozen=True)
class ModeChange:
    """One observed mode compared with the reference mode it was paired to.

    ``mode_number`` is the 1-based reference mode and ``observed_mode_number``
    the 1-based position in the modal result. A change no larger than the
    spectral resolution is ``resolution_limited``: its sign and size are set
    by the frequency grid, not by the structure.
    """

    mode_number: int
    reference_frequency_hz: float
    observed_frequency_hz: float
    change_pct: float
    observed_mode_number: int = 0
    resolution_limited: bool = False


@dataclass(frozen=True)
class HealthAssessment:
    structure_id: str
    status: str
    mode_changes: tuple[ModeChange, ...]
    modal_result: ModalResult | FDDResult
    review_recommended: bool
    evidence_summary: str
    limitations: tuple[str, ...]
    review_threshold_pct: float | None = None

    def to_dict(self) -> dict:
        return {
            "structure_id": self.structure_id,
            "status": self.status,
            "mode_changes": [
                {
                    "mode_number": item.mode_number,
                    "observed_mode_number": item.observed_mode_number,
                    "reference_frequency_hz": item.reference_frequency_hz,
                    "observed_frequency_hz": item.observed_frequency_hz,
                    "change_pct": item.change_pct,
                    "resolution_limited": item.resolution_limited,
                }
                for item in self.mode_changes
            ],
            "modal_result": self.modal_result.to_dict(),
            "review_recommended": self.review_recommended,
            "review_threshold_pct": self.review_threshold_pct,
            "evidence_summary": self.evidence_summary,
            "limitations": list(self.limitations),
        }


@dataclass(frozen=True)
class ReferenceAssessment(HealthAssessment):
    """Reference-only comparison, with detailed evidence when shape pairing is used."""

    shape_pairing: ShapePairing | None = None

    @property
    def reference_id(self) -> str:
        return self.structure_id

    def to_dict(self) -> dict:
        data = super().to_dict()
        data["reference_id"] = self.reference_id
        if self.shape_pairing is not None:
            data["shape_pairing"] = {
                "pairs": [asdict(pair) for pair in self.shape_pairing.pairs],
                "unpaired_reference": [
                    asdict(mode) for mode in self.shape_pairing.unpaired_reference
                ],
                "unpaired_observed": [
                    asdict(mode) for mode in self.shape_pairing.unpaired_observed
                ],
            }
        return data


def validate_review_threshold(value: float | None) -> float | None:
    """Return a finite positive review threshold in percent, or ``None``."""
    if value is None:
        return None
    threshold = float(value)
    if not math.isfinite(threshold) or threshold <= 0.0:
        raise ValueError("review_threshold_pct must be finite and greater than zero, or None")
    return threshold


@overload
def assess(
    *,
    structure: Structure,
    observations: SensorData | MultiChannelData,
    modal_result: ModalResult | FDDResult | None = None,
    review_threshold_pct: float | None = None,
) -> HealthAssessment: ...


@overload
def assess(
    *,
    reference: ModalReference,
    observations: SensorData | MultiChannelData,
    modal_result: ModalResult | FDDResult | None = None,
    review_threshold_pct: float | None = None,
    relative_frequency_window: float | None = None,
    minimum_mac: float | None = None,
) -> ReferenceAssessment: ...


def assess(
    *,
    structure: Structure | None = None,
    reference: ModalReference | None = None,
    observations: SensorData | MultiChannelData,
    modal_result: ModalResult | FDDResult | None = None,
    review_threshold_pct: float | None = None,
    relative_frequency_window: float | None = None,
    minimum_mac: float | None = None,
) -> HealthAssessment:
    """Compare observed frequencies with the structure's preserved baseline.

    Observed modes are paired with reference modes by nearest frequency (see
    :func:`timoshenko.modal.pair_modes`). ``review_recommended`` is raised
    only when the caller supplies ``review_threshold_pct`` and a paired mode
    drops by at least that percentage by more than the spectral resolution.
    The engine does not choose that threshold: a meaningful value depends on
    the asset, its environmental variability, and a calibrated baseline.
    No safety category or probability of failure is assigned.

    Pass exactly one of `structure` and `reference`. Reference-only assessment
    does not update a model. Pass both shape thresholds to opt into FDD shape
    pairing; otherwise reference-only assessment uses frequency alone.
    """
    if reference is not None:
        if structure is not None:
            raise ValueError("structure and reference are mutually exclusive")
        return _assess_reference(
            reference,
            observations,
            modal_result,
            review_threshold_pct,
            relative_frequency_window,
            minimum_mac,
        )
    if relative_frequency_window is not None or minimum_mac is not None:
        raise ValueError("shape thresholds require a modal reference")
    if not isinstance(structure, Structure):
        raise TypeError("structure must be a timoshenko.Structure")
    if not isinstance(observations, (SensorData, MultiChannelData)):
        raise TypeError("observations must be SensorData or MultiChannelData")
    threshold = validate_review_threshold(review_threshold_pct)
    if modal_result is not None:
        result = modal_result
    elif isinstance(observations, SensorData):
        result = identify(observations)
    else:
        result = identify_fdd(observations)
    if not isinstance(result, (ModalResult, FDDResult)):
        raise TypeError("modal_result must be a ModalResult or FDDResult")
    baseline_frequencies = structure.baseline_frequencies_hz
    pairs = pair_modes(baseline_frequencies, result.frequencies_hz)
    changes = []
    for reference_index, observed_index in pairs:
        reference_hz = float(baseline_frequencies[reference_index])
        observed_hz = float(result.modes[observed_index].frequency_hz)
        changes.append(
            ModeChange(
                mode_number=reference_index + 1,
                reference_frequency_hz=reference_hz,
                observed_frequency_hz=observed_hz,
                change_pct=100.0 * (observed_hz - reference_hz) / reference_hz,
                observed_mode_number=observed_index + 1,
                resolution_limited=abs(observed_hz - reference_hz) <= result.resolution_hz,
            )
        )
    enough = result.status == "ok" and bool(changes)
    status = "evidence_available" if enough else "insufficient_evidence"
    summary = (
        f"Compared {len(changes)} observed mode(s) with the reference model."
        if enough
        else "No usable modal frequency could be compared with the reference model."
    )
    notes = [
        "Frequency shifts can have several causes, including temperature, boundary conditions, sensor placement, and structural change.",
        "This assessment is not a diagnosis of damage or a statement of structural safety.",
    ]
    unpaired = len(result.modes) - len(changes)
    if unpaired:
        notes.append(
            f"{unpaired} observed peak(s) were not paired with a reference mode and were not compared."
        )
    if threshold is None:
        notes.append(
            "No review threshold was supplied, so no review flag is raised; choose one from a calibrated baseline."
        )
    review = threshold is not None and any(
        not change.resolution_limited and change.change_pct <= -threshold for change in changes
    )
    return HealthAssessment(
        structure_id=structure.structure_id,
        status=status,
        mode_changes=tuple(changes),
        modal_result=result,
        review_recommended=review,
        evidence_summary=summary,
        limitations=tuple(notes),
        review_threshold_pct=threshold,
    )


def _assess_reference(
    reference: ModalReference,
    observations: SensorData | MultiChannelData,
    modal_result: ModalResult | FDDResult | None,
    review_threshold_pct: float | None,
    relative_frequency_window: float | None,
    minimum_mac: float | None,
) -> ReferenceAssessment:
    if not isinstance(reference, ModalReference):
        raise TypeError("reference must be a ModalReference")
    if not isinstance(observations, (SensorData, MultiChannelData)):
        raise TypeError("observations must be SensorData or MultiChannelData")
    if (relative_frequency_window is None) != (minimum_mac is None):
        raise ValueError("shape pairing requires both relative_frequency_window and minimum_mac")
    shape_requested = relative_frequency_window is not None and minimum_mac is not None
    if shape_requested and not isinstance(observations, MultiChannelData):
        raise TypeError("shape pairing requires multichannel observations")
    threshold = validate_review_threshold(review_threshold_pct)
    if modal_result is not None:
        result = modal_result
    elif isinstance(observations, SensorData):
        result = identify(observations)
    else:
        result = identify_fdd(observations)
    if not isinstance(result, (ModalResult, FDDResult)):
        raise TypeError("modal_result must be a ModalResult or FDDResult")
    if not math.isfinite(result.resolution_hz) or result.resolution_hz <= 0:
        raise ValueError("modal resolution must be finite and positive")

    pairing = None
    freqs = dict(zip(reference.source_mode_indices, reference.frequencies_hz, strict=True))
    if relative_frequency_window is not None and minimum_mac is not None:
        if not isinstance(result, FDDResult) or not isinstance(observations, MultiChannelData):
            raise TypeError("shape pairing requires an FDDResult and multichannel observations")
        input_units = dict(zip(observations.channel_ids, observations.units, strict=True))
        if (
            dict(zip(result.channel_ids, result.units, strict=True)) != input_units
            or result.sampling_hz != observations.sampling_hz
            or result.sample_count != observations.sample_count
        ):
            raise ValueError("FDD result metadata must match the supplied observations")
        pairing = pair_modes_by_shape(
            reference,
            result,
            relative_frequency_window=relative_frequency_window,
            minimum_mac=minimum_mac,
        )
        indices = [(pair.reference_index, pair.observed_index) for pair in pairing.pairs]
    else:
        indices = [
            (reference.source_mode_indices[j], i)
            for j, i in pair_modes(reference.frequencies_hz, result.frequencies_hz)
        ]

    changes = []
    for j, i in indices:
        ref_hz, obs_hz = freqs[j], result.frequencies_hz[i]
        delta = obs_hz - ref_hz
        changes.append(
            ModeChange(
                mode_number=j + 1,
                reference_frequency_hz=ref_hz,
                observed_frequency_hz=obs_hz,
                change_pct=100 * (delta / ref_hz),
                observed_mode_number=i + 1,
                resolution_limited=abs(delta) <= result.resolution_hz,
            )
        )
    enough = result.status == "ok" and bool(changes)
    notes = [
        "Frequency shifts have multiple possible causes and are not a diagnosis of damage.",
        "Comparison to an independent modal reference does not establish structural safety.",
    ]
    if threshold is None:
        notes.append("No review threshold was supplied, so no review flag is raised.")
    if pairing is None:
        notes.append("Frequency-only pairing does not verify matching mode shapes.")
    return ReferenceAssessment(
        structure_id=reference.reference_id,
        status="evidence_available" if enough else "insufficient_evidence",
        mode_changes=tuple(changes),
        modal_result=result,
        review_recommended=enough
        and threshold is not None
        and any(
            not change.resolution_limited and change.change_pct <= -threshold for change in changes
        ),
        evidence_summary=(
            f"Compared {len(changes)} observed mode(s) with the modal reference."
            if enough
            else "No usable mode evidence could be compared with the modal reference."
        ),
        limitations=tuple(notes),
        review_threshold_pct=threshold,
        shape_pairing=pairing,
    )
