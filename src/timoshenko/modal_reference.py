"""Modal reference in the caller's explicitly mapped measurement coordinates."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import math
from typing import Literal

from .structural import ModalAnalysisResult


@dataclass(frozen=True)
class ModalReference:
    """Positive frequencies in Hz, optional shapes in channel order and solver indices."""

    reference_id: str
    frequencies_hz: tuple[float, ...]
    channel_names: tuple[str, ...] = ()
    shapes: tuple[tuple[complex, ...], ...] = ()
    source_mode_indices: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.reference_id, str) or not self.reference_id.strip():
            raise ValueError("reference_id must be nonempty")
        freqs = tuple(float(x) for x in self.frequencies_hz)
        if not freqs or any(not math.isfinite(x) or x <= 0 for x in freqs):
            raise ValueError("frequencies must be finite and positive")
        ids = tuple(self.source_mode_indices) or tuple(range(len(freqs)))
        if (
            len(ids) != len(freqs)
            or any(type(i) is not int or i < 0 for i in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("source indices must be distinct nonnegative integers")
        names = tuple(self.channel_names)
        if any(not isinstance(n, str) or not n.strip() for n in names):
            raise ValueError("channel names must be nonempty strings")
        if len(set(names)) != len(names):
            raise ValueError("channel names must be unique")
        shapes = tuple(tuple(complex(x) for x in row) for row in self.shapes)
        if names or shapes:
            if not names or len(shapes) != len(freqs):
                raise ValueError("shapes require channels and one row per frequency")
            for row in shapes:
                if (
                    len(row) != len(names)
                    or not any(row)
                    or any(not math.isfinite(x.real) or not math.isfinite(x.imag) for x in row)
                ):
                    raise ValueError("projected shapes must be finite and nonzero")
        object.__setattr__(self, "frequencies_hz", freqs)
        object.__setattr__(self, "channel_names", names)
        object.__setattr__(self, "shapes", shapes)
        object.__setattr__(self, "source_mode_indices", ids)

    @classmethod
    def from_modal_analysis(
        cls,
        result: ModalAnalysisResult,
        *,
        reference_id: str,
        channel_names: Sequence[str],
        channel_to_dof: Mapping[str, tuple[int, Literal["ux", "uy"]]],
        mode_indices: Sequence[int] | None = None,
    ) -> ModalReference:
        """Project planar translations onto named sensors with compatible axes/units.

        Select positive solver modes explicitly if the result contains rigid modes.
        """
        if not isinstance(result, ModalAnalysisResult):
            raise TypeError("expected a planar ModalAnalysisResult")
        names = tuple(channel_names)
        if not names or set(names) != set(channel_to_dof):
            raise ValueError("mapping must cover exactly the named channels")
        count = len(result.frequencies_hz)
        if len(result.mode_shapes) != count:
            raise ValueError("solver frequency and shape counts differ")
        selected = tuple(range(count)) if mode_indices is None else tuple(mode_indices)
        if not selected or any(type(i) is not int or not 0 <= i < count for i in selected):
            raise ValueError("mode indices must select existing solver modes")
        dofs = [channel_to_dof[name] for name in names]
        if any(type(n) is not int or n < 0 or axis not in ("ux", "uy") for n, axis in dofs):
            raise ValueError("each DOF requires a nonnegative node and ux or uy")
        shapes = []
        for i in selected:
            mode = result.mode_shapes[i]
            if any(n >= len(mode) or len(mode[n]) != 3 for n, _ in dofs):
                raise ValueError("mapped DOF is not present in the planar shape")
            shapes.append(tuple(complex(mode[n][1 if axis == "uy" else 0]) for n, axis in dofs))
        return cls(
            reference_id,
            tuple(result.frequencies_hz[i] for i in selected),
            names,
            tuple(shapes),
            selected,
        )
