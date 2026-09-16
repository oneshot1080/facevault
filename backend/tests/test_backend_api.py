import json
from types import SimpleNamespace

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.db.models import Base, Embedding, Face, ModelVersion, Person, StagingItem, Subcluster
from facevault.service.backend_api import BackendApi


@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


@pytest.mark.parametrize(
    ("target_embedding_version", "known_embedding_version"),
    [(None, "bgr-v1"), ("bgr-v1", "latest")],
    ids=["unversioned-target", "mismatched-exemplar"],
)
def test_auto_classify_staging_skips_embeddings_without_matching_version(
    session_factory, target_embedding_version, known_embedding_version,
):
    session = session_factory()
    old_version = ModelVersion(model_name="buffalo_l", version_tag="latest", dim=2)
    bgr_version = ModelVersion(model_name="buffalo_l", version_tag="bgr-v1", dim=2)
    person = Person(display_name="Known", status="active")
    session.add_all([old_version, bgr_version, person])
    session.flush()
    versions = {"latest": old_version.model_version_id, "bgr-v1": bgr_version.model_version_id}
    vector = np.array([1.0, 0.0], dtype=np.float32)
    known_embedding = Embedding(vector=vector.tobytes(), dim=2, model_version_id=versions[known_embedding_version])
    target_embedding = Embedding(
        vector=vector.tobytes(), dim=2,
        model_version_id=versions[target_embedding_version] if target_embedding_version else None,
    )
    session.add_all([known_embedding, target_embedding])
    session.flush()
    known_face = Face(embedding_id=known_embedding.embedding_id, model_version_id=bgr_version.model_version_id)
    target_face = Face(embedding_id=target_embedding.embedding_id, model_version_id=bgr_version.model_version_id)
    session.add_all([known_face, target_face])
    session.flush()
    session.add(Subcluster(
        person_id=person.person_id, exemplar_face_ids=json.dumps([known_face.face_id]),
        member_count=1, intra_mean=0.0, intra_std=0.0, status="active",
    ))
    session.add(StagingItem(item_type="uncertain_face", payload_json="{}", representative_face_id=target_face.face_id))
    session.commit()
    session.close()

    api = BackendApi(session_factory)
    resolutions = []
    api.resolve_staging_items = lambda ids, resolution: resolutions.append((ids, resolution)) or {"success": True}

    result = api.auto_classify_staging()

    assert result["classifiedCount"] == 0
    assert resolutions == []


def test_run_gpu_benchmark_uses_detect_faces(session_factory, monkeypatch):
    class FakeFaceApp:
        models = {}

        def get(self, image):
            raise AssertionError("benchmark bypassed detect_faces")

    class FakeEngine:
        _active_backend = "cpu"

        def __init__(self):
            self._app = FakeFaceApp()
            self.calls = 0

        def detect_faces(self, image):
            self.calls += 1
            return []

    engine = FakeEngine()
    api = BackendApi(session_factory)
    monkeypatch.setattr(api, "_get_engines", lambda backend, device: (engine, None))
    monkeypatch.setattr("facevault.service.backend_api.time.sleep", lambda seconds: None)
    monkeypatch.setattr(
        "facevault.service.backend_api.subprocess.run", lambda *args, **kwargs: SimpleNamespace(stdout="GPU\n"),
    )

    api.run_gpu_benchmark()

    assert engine.calls == 13
