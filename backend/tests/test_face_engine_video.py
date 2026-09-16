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


def test_analyze_video_faces_groups_repeated_identity_into_one_representative(monkeypatch, tmp_path):
    class MockFace:
        def __init__(self, bbox, det_score, embedding, quality_score=0.8):
            self.bbox = bbox
            self.det_score = det_score
            self.embedding = embedding
            self.pose = [0.0, 0.0, 0.0]

    v1 = np.ones(512, dtype=np.float32)

    # Return same identity across frames with varying quality/size
    faces_seq = [
        [MockFace((10, 10, 60, 60), 0.90, v1)],
        [MockFace((10, 10, 80, 80), 0.95, v1)],
    ]

    class FakeCapture:
        def __init__(self):
            self.idx = 0
        def isOpened(self): return True
        def get(self, prop): return 100
        def set(self, prop, val): pass
        def read(self):
            # 200x200 textured frame so quality score doesn't gate on blur
            frame = np.random.RandomState(42).randint(0, 256, (200, 200, 3), dtype=np.uint8)
            return True, frame
        def release(self): pass

    call_count = [0]
    def fake_detect(frame):
        res = faces_seq[call_count[0] % len(faces_seq)]
        call_count[0] += 1
        return res

    monkeypatch.setattr(cv2, "VideoCapture", lambda path: FakeCapture())
    engine = FaceEngine()
    engine._app = object()
    monkeypatch.setattr(engine, "detect_faces", fake_detect)

    results = engine.analyze_video_faces(tmp_path / "clip.mp4")

    assert len(results) == 1
    assert results[0].has_face is True
    assert np.allclose(results[0].embedding, v1)
    # Selected representative is the higher quality / larger bbox
    assert results[0].bbox == (10, 10, 80, 80)
    assert results[0].face_count == 11


def test_analyze_video_faces_separates_orthogonal_identities_into_representatives(monkeypatch, tmp_path):
    class MockFace:
        def __init__(self, bbox, det_score, embedding):
            self.bbox = bbox
            self.det_score = det_score
            self.embedding = embedding
            self.pose = [0.0, 0.0, 0.0]

    v1 = np.zeros(512, dtype=np.float32); v1[0] = 1.0
    v2 = np.zeros(512, dtype=np.float32); v2[1] = 1.0

    class FakeCapture:
        def isOpened(self): return True
        def get(self, prop): return 100
        def set(self, prop, val): pass
        def read(self):
            frame = np.random.RandomState(42).randint(0, 256, (200, 200, 3), dtype=np.uint8)
            return True, frame
        def release(self): pass

    # In each frame, two distinct people are visible
    def fake_detect(frame):
        return [
            MockFace((10, 10, 70, 70), 0.95, v1),
            MockFace((80, 80, 140, 140), 0.92, v2),
        ]

    monkeypatch.setattr(cv2, "VideoCapture", lambda path: FakeCapture())
    engine = FaceEngine()
    engine._app = object()
    monkeypatch.setattr(engine, "detect_faces", fake_detect)

    results = engine.analyze_video_faces(tmp_path / "clip.mp4")

    assert len(results) == 2
    assert any(np.allclose(r.embedding, v1) for r in results)
    assert any(np.allclose(r.embedding, v2) for r in results)


def test_analyze_video_faces_adaptive_detects_scene_cuts(monkeypatch, tmp_path):
    # Video with 500 frames:
    # Frames 0..199: Scene A (black image)
    # Frames 200..499: Scene B (white image with sudden transition at frame 200)
    class FakeCapture:
        def __init__(self):
            self.pos = 0
            self.total_frames = 500
            self.fps = 25.0

        def isOpened(self):
            return True

        def get(self, prop):
            if prop == cv2.CAP_PROP_FRAME_COUNT:
                return self.total_frames
            if prop == cv2.CAP_PROP_FPS:
                return self.fps
            return 0

        def set(self, prop, val):
            if prop == cv2.CAP_PROP_POS_FRAMES:
                self.pos = int(val)

        def read(self):
            if self.pos >= self.total_frames:
                return False, None
            # Return different scenes
            if self.pos < 200:
                frame = np.zeros((120, 160, 3), dtype=np.uint8)
            else:
                frame = np.ones((120, 160, 3), dtype=np.uint8) * 255
            self.pos += 1
            return True, frame

        def release(self):
            pass

    sampled_indices = []
    class FakeFaceApp:
        def get(self, frame):
            return []

    monkeypatch.setattr(cv2, "VideoCapture", lambda path: FakeCapture())
    engine = FaceEngine()
    engine._app = FakeFaceApp()

    # Track which frames get sent to detect_faces
    def tracking_detect(frame):
        return []

    # Get adaptive keyframes directly
    cap = FakeCapture()
    keyframes = engine.sample_adaptive_keyframes(cap, total_frames=500, fps=25.0, max_frames=15)
    
    # Verify keyframes contain scene cut near frame 200
    assert len(keyframes) <= 15
    assert len(keyframes) >= 3
    # Check that there is a keyframe near the scene boundary (around frame 200)
    assert any(abs(k - 200) <= 25 for k in keyframes)
    # Check start and end coverage
    assert min(keyframes) < 50
    assert max(keyframes) > 400


