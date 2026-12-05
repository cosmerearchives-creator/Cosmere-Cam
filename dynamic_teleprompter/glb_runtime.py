"""Experimental GLB avatar compositor.

The rendering worker owns its OpenGL context; Qt only receives a transparent
RGBA image for the existing canvas, recorder and editable foreground pipeline.
No render contexts or Qt widgets are created in the recording/audio threads.
"""
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QImage, QPainter

MAX_EDGE = 720
FPS = 24
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GLB GPU Render")
_lock = threading.Lock()
_entries = {}
_errors = {}


def inspect_glb(path):
    """Check format before starting expensive work or creating an OpenGL context."""
    source = Path(path).expanduser().resolve()
    if source.suffix.lower() != '.glb' or not source.is_file():
        raise ValueError("Select an existing .glb model.")
    if source.stat().st_size > 250 * 1024 * 1024:
        raise ValueError("GLB exceeds the 250 MB prototype limit.")
    with source.open('rb') as stream:
        if stream.read(4) != b'glTF' or int.from_bytes(stream.read(4), 'little') != 2:
            raise ValueError("Invalid glTF 2.0 binary model header.")
        declared = int.from_bytes(stream.read(4), 'little')
    if declared != source.stat().st_size:
        raise ValueError("GLB header length does not match file size.")
    return {'path': str(source), 'name': source.stem, 'bytes': declared}


def camera_pose_y_up(distance, radius):
    """Camera frame for glTF's +Y-up, +Z-facing model coordinates."""
    import numpy as np
    pose = np.eye(4)
    pose[:3, 3] = [0., radius * .08, distance]
    forward = -pose[:3, 3] / np.linalg.norm(pose[:3, 3])
    right = np.cross(forward, np.array([0., 1., 0.]))
    right /= np.linalg.norm(right)
    up = np.cross(right, forward)
    pose[:3, 0], pose[:3, 1], pose[:3, 2] = right, up, -forward
    return pose


def _render(job):
    """Worker-only scene load and offscreen OpenGL draw; return copied RGBA bytes."""
    import numpy as np
    import trimesh
    import pyrender
    path, width, height = job
    scene = trimesh.load(path, force='scene', process=False)
    if not scene.geometry:
        raise ValueError("GLB has no visible geometry.")
    bounds = scene.bounds
    if bounds is None or not np.isfinite(bounds).all():
        raise ValueError("GLB has invalid geometry bounds.")
    center = bounds.mean(axis=0)
    radius = max(float(np.linalg.norm(bounds[1] - bounds[0])) * .5, .01)
    scene.apply_translation(-center)
    rendered = pyrender.Scene.from_trimesh_scene(scene, bg_color=[0, 0, 0, 0], ambient_light=[.55, .55, .55])
    camera = pyrender.PerspectiveCamera(yfov=math.radians(38), aspectRatio=width / height)
    distance = radius / math.sin(math.radians(19)) * 1.15
    # glTF 2.0 is Y-up. The old Z-up camera viewed humanoids edge-on.
    pose = camera_pose_y_up(distance, radius)
    rendered.add(camera, pose=pose)
    light = pyrender.DirectionalLight(color=np.ones(3), intensity=2.0)
    rendered.add(light, pose=pose)
    renderer = pyrender.OffscreenRenderer(width, height)
    try:
        color, _ = renderer.render(rendered, flags=pyrender.RenderFlags.RGBA)
        return color.copy().tobytes()
    finally:
        renderer.delete()


def glb_error(path):
    with _lock:
        return _errors.get(str(path), '')


def glb_status(path):
    """Expose asynchronous renderer failures instead of leaving an empty preview."""
    path = str(path)
    with _lock:
        error = _errors.get(path)
        if error:
            return 'Error: ' + error
        entries = [entry for key, entry in _entries.items() if key[0] == path]
        if any(not entry['image'].isNull() for entry in entries):
            return 'Ready'
        if any(entry['future'] is not None for entry in entries):
            return 'Rendering...'
        return 'Waiting for preview'


def _complete(key, future, width, height):
    try:
        blob = future.result()
        image = QImage(blob, width, height, width * 4, QImage.Format.Format_RGBA8888).copy()
        error = ''
    except Exception as exc:
        image = QImage()
        error = str(exc)
    with _lock:
        entry = _entries.get(key)
        if entry and entry['future'] is future:
            entry['image'] = image
            entry['future'] = None
        if error:
            _errors[key[0]] = error
        else:
            _errors.pop(key[0], None)


def draw_glb(painter, layer, canvas_size):
    """Composite the latest nonblocking GPU-rendered model image onto the canvas."""
    path = str(layer.get('path', ''))
    width, height = map(int, canvas_size)
    if not path or width < 1 or height < 1:
        return
    factor = min(1., MAX_EDGE / max(width, height))
    rw, rh = max(1, round(width * factor)), max(1, round(height * factor))
    key = (path, rw, rh)
    with _lock:
        entry = _entries.get(key)
        if entry is None:
            entry = _entries[key] = {'image': QImage(), 'future': None}
            if len(_entries) > 4:
                for old in tuple(_entries):
                    if old != key and _entries[old]['future'] is None:
                        del _entries[old]
                        break
        if entry['future'] is None and entry['image'].isNull() and path not in _errors:
            future = _executor.submit(_render, key)
            entry['future'] = future
            future.add_done_callback(lambda result, k=key, w=rw, h=rh: _complete(k, result, w, h))
        image = QImage(entry['image'])
    if image.isNull():
        return
    painter.save()
    try:
        painter.translate(width * float(layer.get('x', 0)) / 100., height * float(layer.get('y', 0)) / 100.)
        scale = max(.01, float(layer.get('scale', 1.)))
        painter.translate(width / 2., height / 2.)
        painter.scale(scale, scale)
        painter.translate(-width / 2., -height / 2.)
        painter.setOpacity(max(0., min(1., float(layer.get('opacity', 100)) / 100.)))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(QRectF(0, 0, width, height), image)
    finally:
        painter.restore()
