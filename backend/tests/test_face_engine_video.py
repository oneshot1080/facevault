import cv2
import numpy as np

from facevault.engine.face_engine import FaceEngine


def test_analyze_video_samples_exactly_the_agreed_eleven_positions(monkeypatch, tmp_path):
    positions = []

    class FakeCapture:
        def isOpened(self):
            return True

        def get(self, property_id):
            assert property_id == cv2.CAP_PROP_FRAME_COUNT
            return 1000

        def set(self, property_id, value):
            assert property_id == cv2.CAP_PROP_POS_FRAMES
            positions.append(int(value))

        def read(self):
            return True, np.zeros((20, 20, 3), dtype=np.uint8)

        def release(self):
            pass

    class FakeFaceApp:
        def get(self, rgb):
            return []

    monkeypatch.setattr(cv2, "VideoCapture", lambda path: FakeCapture())
    engine = FaceEngine()
    engine._app = FakeFaceApp()

    result = engine.analyze_video(tmp_path / "clip.mp4")

    assert result.has_face is False
    assert positions == [20, 100, 200, 300, 400, 500, 600, 700, 800, 900, 980]


def test_detect_faces_forwards_bgr_pixels_unchanged():
    received = []

    class FakeFaceApp:
        def get(self, image):
            received.append(image.copy())
            return ["face"]

    image_bgr = np.array([[[11, 22, 33]]], dtype=np.uint8)
    engine = FaceEngine()
    engine._app = FakeFaceApp()

    assert engine.detect_faces(image_bgr) == ["face"]
    assert np.array_equal(received[0], image_bgr)


def test_analyze_video_forwards_bgr_frame_unchanged(monkeypatch, tmp_path):
    frame_bgr = np.array([[[11, 22, 33]]], dtype=np.uint8)
    received = []

    class FakeCapture:
        def isOpened(self):
            return True

        def get(self, property_id):
            return 100

        def set(self, property_id, value):
            pass

        def read(self):
            return True, frame_bgr.copy()

        def release(self):
            pass

    class FakeFaceApp:
        def get(self, image):
            received.append(image.copy())
            return []

    monkeypatch.setattr(cv2, "VideoCapture", lambda path: FakeCapture())
    engine = FaceEngine()
    engine._app = FakeFaceApp()

    engine.analyze_video(tmp_path / "clip.mp4")

    assert len(received) == 11
    assert all(np.array_equal(image, frame_bgr) for image in received)


def test_benchmark_uses_detect_faces(monkeypatch):
    class FakeFaceApp:
        models = {}

        def get(self, image):
            raise AssertionError("benchmark bypassed detect_faces")

    calls = []
    engine = FaceEngine()
    engine._app = FakeFaceApp()
    monkeypatch.setattr(engine, "detect_faces", lambda image: calls.append(image.copy()) or [])

    engine.benchmark(iterations=1)

    assert len(calls) == 4
