"""Deterministic rectangular assignment for already screened modal candidates."""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction

Cost = tuple[Fraction, Fraction, int]
Candidate = tuple[float, float]  # MAC and relative frequency difference
_ZERO: Cost = (Fraction(0), Fraction(0), 0)


def _add(a: Cost, b: Cost) -> Cost:
    return a[0] + b[0], a[1] + b[1], a[2] + b[2]


def _sub(a: Cost, b: Cost) -> Cost:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def assign_shapes(
    candidates: Sequence[Sequence[Candidate | None]],
    reference_order: Sequence[int],
) -> tuple[int | None, ...]:
    """Maximize total MAC, then minimize total relative frequency difference.

    A missing edge is unavailable. A row may remain unmatched, contributing
    zero to both sums. An exactly tied assignment prefers lower reference
    indices in observed-row order, with unmatched ordered last. Consequently,
    a zero-MAC edge with positive delta loses to leaving the row unmatched.
    Maximization uses the exact representation of computed floating scores,
    not an epsilon that could reverse their order.
    """
    n, r = len(candidates), len(reference_order)
    if any(len(row) != r for row in candidates) or len(set(reference_order)) != r:
        raise ValueError("candidate columns must match unique reference indices")
    if not n:
        return ()
    m = r + n
    ordered = sorted(range(r), key=reference_order.__getitem__)
    rank = {col: i for i, col in enumerate(ordered)}
    costs: list[list[Cost | None]] = []
    # Base-r+1 digits encode the final lexical tie without affecting the
    # exact totals in the first two tuple components.
    for i, row in enumerate(candidates):
        weight = (r + 1) ** (n - 1 - i)
        edges: list[Cost | None] = [
            None if c is None else (-Fraction(c[0]), Fraction(c[1]), rank[j] * weight)
            for j, c in enumerate(row)
        ]
        dummy = (Fraction(0), Fraction(0), r * weight)
        costs.append(edges + [dummy] * n)

    # Shortest augmenting path (rectangular Hungarian algorithm). Lexical
    # tuples support the same addition, subtraction and ordered comparison
    # as ordinary scalar costs; forbidden edges are never relaxed.
    u = [_ZERO] * (n + 1)
    v = [_ZERO] * (m + 1)
    matched = [0] * (m + 1)
    way = [0] * (m + 1)
    for row_id in range(1, n + 1):
        matched[0] = row_id
        current = 0
        used = [False] * (m + 1)
        slack: list[Cost | None] = [None] * (m + 1)
        while True:
            used[current] = True
            active_row = matched[current]
            best: Cost | None = None
            next_col = 0
            for j in range(1, m + 1):
                if used[j]:
                    continue
                edge = costs[active_row - 1][j - 1]
                if edge is not None:
                    reduced = _sub(_sub(edge, u[active_row]), v[j])
                    if (old := slack[j]) is None or reduced < old:
                        slack[j], way[j] = reduced, current
                s = slack[j]
                if s is not None and (best is None or s < best):
                    best, next_col = s, j
            assert best is not None  # Dummy unmatched columns ensure feasibility.
            for j in range(m + 1):
                if used[j]:
                    u[matched[j]] = _add(u[matched[j]], best)
                    v[j] = _sub(v[j], best)
                elif (s := slack[j]) is not None:
                    slack[j] = _sub(s, best)
            current = next_col
            if not matched[current]:
                break
        while current:
            previous = way[current]
            matched[current] = matched[previous]
            current = previous

    result: list[int | None] = [None] * n
    for j in range(1, r + 1):
        if matched[j]:
            result[matched[j] - 1] = j - 1
    return tuple(result)
