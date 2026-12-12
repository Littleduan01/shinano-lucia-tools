"""Small geometry tests. No game, Blender or avatar data are required."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from secondary_motion.fabric import decode, ear_grid, encode, project
from secondary_motion.skirt import (
    COLS,
    COUNT,
    FIRST,
    ROWS,
    TOTAL,
    batches,
    coordinates,
    ring_geometry,
)


class BindingTest(unittest.TestCase):
    def test_active_weights_and_static_skin_roundtrip(self):
        joints = np.array([[0, 1, 9, 4095], [12, 2, 4, 0]])
        ids = np.array([[0, 71, 191], [0, 0, 0]])
        weights = np.array([[55, 100, 100], [255, 0, 0]])
        active = np.array([True, False])
        packed = encode(joints, ids, weights, active)
        self.assertEqual(int(packed[0, 3]), 0xB2100FFF)
        np.testing.assert_array_equal(packed[1], joints[1])
        for actual, expected in zip(decode(packed), (ids, weights, active), strict=True):
            np.testing.assert_array_equal(actual, expected)

    def test_bad_indices_weights_and_marker(self):
        j, i, w = np.zeros((3, 4), int), np.zeros((3, 3), int), np.eye(3, dtype=int) * 255
        enabled = np.ones(3, bool)
        for values in [(j + 4096, i, w), (j, i - 1, w), (j, i + 4095, w), (j, i, w - 1)]:
            with self.assertRaises(ValueError):
                encode(*values, enabled)
        packed = encode(j, i, w, enabled)
        packed[0, 3] ^= 0x100000
        with self.assertRaises(ValueError):
            decode(packed)

    def test_ear_mirror_and_boundary_projection(self):
        left, right = ear_grid(1), ear_grid(-1)
        np.testing.assert_allclose(left * [-1, 1, 1], right.reshape(-1, 2, 3)[:, ::-1].reshape(-1, 3))
        grid = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0]])
        ids, weights = project(np.array([[-1.0, 0.2, 1.0], [0.4, 0.7, 0.3]]), grid, np.array([[0, 1, 2, 3]]))
        fitted = (grid[ids] * weights[:, :, None]).sum(1) / 255
        np.testing.assert_allclose(fitted, [[0.0, 0.2, 0.0], [0.4, 0.7, 0.0]], atol=1 / 255)


class HemTest(unittest.TestCase):
    def test_closed_rows_and_rest_frames(self):
        particles, rest, faces, neighbors, adj = ring_geometry()
        self.assertEqual(len(faces), COLS * (ROWS - 1))
        self.assertEqual(len(particles), COUNT)
        np.testing.assert_array_equal(neighbors[0, COLS - 1], 0)
        np.testing.assert_array_equal(neighbors[1, 0], COLS - 1)
        np.testing.assert_allclose(np.linalg.norm(rest[:, 3:7], axis=1), 1, atol=1e-6)
        np.testing.assert_allclose(rest[:, 8] * particles[:, 3], 2, atol=1e-6)
        self.assertTrue((adj[:COLS, 2] == 65535).all() and (adj[COLS:, 2] != 65535).all())
        idx, w = coordinates(particles[:, :3])
        self.assertTrue((idx >= FIRST).all() and (idx < TOTAL).all())
        np.testing.assert_allclose(
            (particles[idx - FIRST, :3] * w[:, :, None]).sum(1) / 255, particles[:, :3], atol=1e-6
        )

    def test_both_simulation_levels(self):
        particles = ring_geometry()[0]
        dtype = np.dtype([("a", "<u2"), ("b", "<u2"), ("length", "<f4"), ("k", "<f4"), ("flag", "<u4")])
        for detailed, expected in [(True, 600), (False, 216)]:
            edges, counts = batches(particles[:, :3], dtype, detailed)
            self.assertEqual(len(edges), expected)
            self.assertEqual(sum(counts), expected)
            self.assertTrue((edges["length"] > 0).all())
            for group in edges.reshape(-1, 8):
                self.assertEqual(len(set(group["a"]) | set(group["b"])), 16)


if __name__ == "__main__":
    unittest.main()
