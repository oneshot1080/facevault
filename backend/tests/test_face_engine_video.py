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
