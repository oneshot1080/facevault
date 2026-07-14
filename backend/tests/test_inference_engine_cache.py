from facevault.service.inference_engine_cache import InferenceEngineCache


class FakeEngine:
    def __init__(self):
        self.initialize_calls = 0

    def initialize(self):
        self.initialize_calls += 1


def test_get_reuses_initialized_pair_for_same_gpu_key():
    created_faces = []
    created_yolos = []

    def face_factory(backend, device_id):
        engine = FakeEngine()
        created_faces.append((backend, device_id, engine))
        return engine

    def yolo_factory():
        engine = FakeEngine()
        created_yolos.append(engine)
        return engine

    cache = InferenceEngineCache(face_factory, yolo_factory)

    first = cache.get("directml", 1)
    second = cache.get("directml", 1)

    assert first == second
    assert len(created_faces) == 1
    assert len(created_yolos) == 1
    assert first[0].initialize_calls == 1
    assert first[1].initialize_calls == 1


def test_get_rebuilds_pair_when_gpu_key_changes_or_cache_is_invalidated():
    created_faces = []

    def face_factory(backend, device_id):
        engine = FakeEngine()
        created_faces.append((backend, device_id, engine))
        return engine

    cache = InferenceEngineCache(face_factory, FakeEngine)

    first = cache.get("directml", 1)
    second = cache.get("directml", 0)
    cache.invalidate()
    third = cache.get("directml", 0)

    assert first != second
    assert second != third
    assert [(backend, device_id) for backend, device_id, _ in created_faces] == [
        ("directml", 1),
        ("directml", 0),
        ("directml", 0),
    ]
