"""Exact small-case oracle and directed assignment regressions."""

from fractions import Fraction
from itertools import product
from random import Random
import unittest

from timoshenko._shape_assignment import assign_shapes


def oracle(matrix, ids):
    def score(choice):
        edges = [matrix[i][j] for i, j in enumerate(choice) if j is not None]
        return (
            -sum(Fraction(x[0]) for x in edges),
            sum(Fraction(x[1]) for x in edges),
            tuple(float("inf") if j is None else ids[j] for j in choice),
        )

    options = [(None, *(j for j, edge in enumerate(row) if edge is not None)) for row in matrix]
    valid = (
        a
        for a in product(*options)
        if len({j for j in a if j is not None}) == sum(j is not None for j in a)
    )
    return min(valid, key=score)


class ShapeAssignmentTests(unittest.TestCase):
    def test_beats_greedy(self):
        self.assertEqual(
            assign_shapes([[(0.9, 0), (0.8, 0.01)], [(0.8, 0.01), None]], [0, 1]), (1, 0)
        )

    def test_both_tie_breaks(self):
        self.assertEqual(assign_shapes([[(1, 0.02), (1, 0.01)]], [0, 1]), (1,))
        self.assertEqual(assign_shapes([[(1, 0.01)] * 2] * 2, [10, 2]), (1, 0))

    def test_zero_and_unmatched(self):
        self.assertEqual(assign_shapes([[(0, 0.01)], [None]], [0]), (None, None))
        self.assertEqual(assign_shapes([[(0, 0)]], [0]), (0,))
        self.assertEqual(assign_shapes([[], []], []), (None, None))
        self.assertEqual(assign_shapes([], [4]), ())

    def test_no_epsilon_reversal(self):
        self.assertEqual(
            assign_shapes([[(0.5, 0), (float.fromhex("0x1.0000000000001p-1"), 1)]], [0, 1]), (1,)
        )

    def test_seeded_oracle(self):
        rng = Random(257)
        for n in range(1, 5):
            for r in range(5):
                for _ in range(24):
                    ids = rng.sample(range(100), r)
                    matrix = [
                        [
                            rng.choice([None, (0, 0), (0, 0.2), (0.5, 0.1), (0.5, 0.2), (0.9, 0.2)])
                            for _ in ids
                        ]
                        for _ in range(n)
                    ]
                    self.assertEqual(assign_shapes(matrix, ids), oracle(matrix, ids), (matrix, ids))
