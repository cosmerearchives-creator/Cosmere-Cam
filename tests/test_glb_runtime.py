"""GLB layer validation and isolated GPU compositing regression tests."""
import os
import sys
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dynamic_teleprompter"))
from PySide6.QtGui import QImage, QPainter
from glb_runtime import inspect_glb, draw_glb, glb_error, camera_pose_y_up
from project_package import references


class GLBTests(unittest.TestCase):
    def setUp(self):
        self.asset = ROOT / "tests" / "fixtures" / "glb_test_primitive.glb"

    def test_inspection_rejects_bad_header(self):
        self.assertEqual(inspect_glb(self.asset)["name"], "glb_test_primitive")
        with self.assertRaises(ValueError):
            inspect_glb(self.asset.with_suffix(".txt"))

    def test_gltf_camera_is_y_up_not_z_up(self):
        pose = camera_pose_y_up(distance=4.0, radius=1.0)
        self.assertGreater(float(pose[1, 1]), .99)
        self.assertGreater(float(pose[0, 0]), .99)
        self.assertGreater(float(pose[2, 3]), 0)
        self.assertAlmostEqual(float(pose[2, 1]), -.02, delta=.04)

    def test_portable_project_includes_glb(self):
        project = {"settings": {"media_layers": [
            {"type": "glb", "path": str(self.asset)}]}}
        self.assertIn((str(self.asset), False), list(references(project)))

    def test_gpu_render_composites_into_transparent_qt_canvas(self):
        layer = {"type": "glb", "path": str(self.asset), "x": 0, "y": 0, "scale": 1}
        image = QImage(160, 160, QImage.Format.Format_ARGB32_Premultiplied)
        until = time.monotonic() + 10
        while time.monotonic() < until:
            image.fill(0)
            painter = QPainter(image)
            draw_glb(painter, layer, (160, 160))
            painter.end()
            if glb_error(str(self.asset)):
                error = glb_error(str(self.asset))
                if 'glCreateShader is not exported' in error or 'OpenGL 2.0 is required' in error:
                    self.skipTest('CI GPU unavailable: ' + error)
                self.fail(error)
            if image.pixelColor(80, 80).alpha() > 0:
                break
            time.sleep(.15)
        self.assertGreater(image.pixelColor(80, 80).alpha(), 0)
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)


if __name__ == "__main__":
    unittest.main()
