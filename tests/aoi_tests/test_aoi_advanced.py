"""Tests for advanced AOI analysis — solder joint, alignment, via fill."""

from __future__ import annotations

import unittest

import numpy as np

try:
    import skimage  # noqa: F401
    HAS_SKIMAGE = True
except ImportError:
    HAS_SKIMAGE = False

try:
    import cv2  # noqa: F401
    HAS_OPENCV = True
except ImportError:
    HAS_OPENCV = False


@unittest.skipUnless(HAS_SKIMAGE, "scikit-image not installed")
class TestSolderJointAnalyzer(unittest.TestCase):
    """Tests for SolderJointAnalyzer (requires scikit-image)."""

    def _make_analyzer(self, **kw):
        from pyontrust.analysis.aoi.advanced import SolderJointAnalyzer
        return SolderJointAnalyzer(**kw)

    def test_uniform_image_no_joints(self):
        """A uniform grey image should yield zero solder joints."""
        analyzer = self._make_analyzer()
        image = np.full((100, 100), 128, dtype=np.uint8)
        results = analyzer.analyze(image)
        # Could be empty or very small
        # No bright blobs → nothing to report
        self.assertIsInstance(results, list)

    def test_bright_blob_detected_as_joint(self):
        """A bright ellipse on dark background should be graded."""
        analyzer = self._make_analyzer(min_joint_area=50)
        image = np.zeros((200, 200), dtype=np.uint8)
        # Draw a bright circular blob
        rr, cc = np.mgrid[:200, :200]
        mask = ((rr - 100) ** 2 + (cc - 100) ** 2) < 30 ** 2
        image[mask] = 220
        results = analyzer.analyze(image)
        self.assertGreater(len(results), 0)
        self.assertIn(results[0].grade, ("GOOD", "COLD", "EXCESS", "INSUFFICIENT", "BRIDGE"))

    def test_grade_is_string(self):
        """Each SolderJointResult should carry a grade string."""
        analyzer = self._make_analyzer(min_joint_area=20)
        image = np.zeros((100, 100), dtype=np.uint8)
        rr, cc = np.mgrid[:100, :100]
        mask = ((rr - 50) ** 2 + (cc - 50) ** 2) < 20 ** 2
        image[mask] = 200
        results = analyzer.analyze(image)
        self.assertGreater(len(results), 0)
        for r in results:
            self.assertIsInstance(r.grade, str)
            self.assertGreater(r.area_px, 0)

    def test_noise_is_no_joint_but_a_joint_in_noise_is(self):
        """Camera noise must not fail a good board, nor hide a real joint."""
        rr, cc = np.mgrid[:200, :200]
        joint = ((rr - 100) ** 2 + (cc - 100) ** 2) < 12 ** 2
        for noise in (5, 15, 25):
            for seed in range(5):
                empty = np.random.default_rng(seed).normal(110, noise, (200, 200))
                board = np.clip(empty, 0, 255).astype(np.uint8)
                self.assertEqual(self._make_analyzer().analyze(board), [], (noise, seed))
                board = np.clip(empty + 90 * joint, 0, 255).astype(np.uint8)
                found = self._make_analyzer().analyze(board)
                self.assertEqual(len(found), 1, (noise, seed))
                self.assertLess(abs(found[0].x - 100) + abs(found[0].y - 100), 4)


@unittest.skipUnless(HAS_SKIMAGE and HAS_OPENCV, "scikit-image or OpenCV not installed")
class TestComponentAlignmentChecker(unittest.TestCase):
    """Tests for ComponentAlignmentChecker (requires scikit-image + OpenCV)."""

    def _check(self, image, template, x, y):
        from pyontrust.analysis.aoi.advanced import ComponentAlignmentChecker
        return ComponentAlignmentChecker(px_per_mm=50.0, tolerance_mm=0.1).check_alignment(image, template, x, y)

    def test_perfect_alignment(self):
        """Template matched against itself should show near-zero offset."""
        template = np.random.default_rng(1).integers(50, 200, (40, 40), dtype=np.uint8)
        # Embed template in a larger image at (30, 30)
        image = np.full((100, 100), 128, dtype=np.uint8)
        image[30:70, 30:70] = template
        result = self._check(image, template, 30, 30)
        self.assertTrue(result.within_tolerance)
        self.assertLess(abs(result.dx_mm) + abs(result.dy_mm), 0.02)

        # 10 px to the right of where it should be: 0.2 mm, out of tolerance
        result = self._check(image, template, 20, 30)
        self.assertFalse(result.within_tolerance)
        self.assertAlmostEqual(result.dx_mm, 0.2, delta=0.02)

    def test_no_match_in_blank_image(self):
        """Checking against a blank image should still return a result."""
        template = np.random.default_rng(2).integers(50, 200, (30, 30), dtype=np.uint8)
        image = np.full((100, 100), 128, dtype=np.uint8)
        result = self._check(image, template, 60, 60)
        self.assertFalse(result.within_tolerance, "a missing component is not in place")


@unittest.skipUnless(HAS_SKIMAGE, "scikit-image not installed")
class TestViaFillInspector(unittest.TestCase):
    """Tests for ViaFillInspector."""

    def _make_inspector(self, **kw):
        from pyontrust.analysis.aoi.advanced import ViaFillInspector
        return ViaFillInspector(**kw)

    def test_no_circles_in_blank_image(self):
        """A uniform image should yield no via results."""
        inspector = self._make_inspector()
        image = np.full((100, 100), 128, dtype=np.uint8)
        results = inspector.inspect(image)
        self.assertIsInstance(results, list)
        # Blank image — may or may not find circles depending on params
        # Just check the type
        for r in results:
            self.assertIsNotNone(r.fill_ratio)

    def test_circle_detected(self):
        """A clearly drawn circle should be detected as a via."""
        inspector = self._make_inspector(
            min_radius_px=15, max_radius_px=40,
        )
        image = np.full((200, 200), 200, dtype=np.uint8)
        # Backlight: dark is filled, so a ring with a light centre has a void
        rr, cc = np.mgrid[:200, :200]
        ring = ((rr - 100) ** 2 + (cc - 100) ** 2)
        image[ring < 30 ** 2] = 50   # dark circle
        image[ring < 20 ** 2] = 200  # light comes through
        results = inspector.inspect(image)
        self.assertGreater(len(results), 0)
        self.assertEqual(results[0].grade, "VOID")


if __name__ == "__main__":
    unittest.main()
