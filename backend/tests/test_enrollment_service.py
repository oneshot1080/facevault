import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.uow import UnitOfWork
from facevault.core.enrollment_service import EnrollmentService
from facevault.db.models import Base, Person, Subcluster, SubclusterMember, Face, Embedding, Photo, ModelVersion


class DummyFaceResult:
    def __init__(self, embedding, bbox=(10, 10, 100, 100), det_score=0.95):
        self.has_face = True
        self.embedding = embedding
        self.bbox = bbox
        self.det_score = det_score
        self.quality_score = 0.95
        self.pose_yaw = 0.0
        self.pose_pitch = 0.0


class DummyFaceEngine:
    def __init__(self):
        self.calls = []

    def analyze_image(self, path):
        self.calls.append(path)
        vec = np.ones(512, dtype=np.float32)
        vec /= np.linalg.norm(vec)
        return DummyFaceResult(vec)


@pytest.fixture
def uow():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    uow = UnitOfWork(factory)
    with uow:
        mv = ModelVersion(model_name="buffalo_l", version_tag="latest", dim=512)
        uow.session.add(mv)
        uow.commit()
    return uow


def test_enroll_new_person_with_face_ids(uow):
    with uow:
        p = Photo(file_path="dummy.jpg", file_hash="hash1", status="active")
        uow.session.add(p)
        uow.session.flush()

        emb1 = Embedding(vector=np.ones(512, dtype=np.float32).tobytes(), dim=512)
        emb2 = Embedding(vector=(np.ones(512, dtype=np.float32) * 2).tobytes(), dim=512)
        uow.session.add_all([emb1, emb2])
        uow.session.flush()

        f1 = Face(
            photo_id=p.photo_id,
            bbox_x=0,
            bbox_y=0,
            bbox_w=50,
            bbox_h=50,
            detection_confidence=0.9,
            quality_score=0.9,
            embedding_id=emb1.embedding_id,
        )
        f2 = Face(
            photo_id=p.photo_id,
            bbox_x=0,
            bbox_y=0,
            bbox_w=50,
            bbox_h=50,
            detection_confidence=0.9,
            quality_score=0.9,
            embedding_id=emb2.embedding_id,
        )
        uow.session.add_all([f1, f2])
        uow.commit()

        f1_id, f2_id = f1.face_id, f2.face_id

    service = EnrollmentService(uow)
    res = service.enroll_person(name="Alice", face_ids=[f1_id, f2_id])

    assert res["person_id"] > 0
    assert res["display_name"] == "Alice"
    assert res["samples_enrolled"] == 2
    assert set(res["exemplar_face_ids"]) == {f1_id, f2_id}

    with uow:
        sub = uow.session.get(Subcluster, res["primary_subcluster_id"])
        assert sub is not None
        assert sub.person_id == res["person_id"]
        assert sub.member_count == 2

        # Check members in SubclusterMember
        members = uow.session.query(SubclusterMember).filter_by(subcluster_id=sub.subcluster_id).all()
        assert len(members) == 2
        member_fids = {m.face_id for m in members}
        assert member_fids == {f1_id, f2_id}


def test_enroll_with_sample_paths(uow, tmp_path):
    dummy_img = tmp_path / "sample1.jpg"
    dummy_img.write_bytes(b"dummy image bytes for enrollment")

    face_engine = DummyFaceEngine()
    service = EnrollmentService(uow, face_engine=face_engine)

    res = service.enroll_person(name="Bob", sample_paths=[str(dummy_img)])

    assert res["person_id"] > 0
    assert res["display_name"] == "Bob"
    assert res["samples_enrolled"] == 1
    assert len(res["exemplar_face_ids"]) == 1
    assert len(face_engine.calls) == 1

    with uow:
        sub = uow.session.get(Subcluster, res["primary_subcluster_id"])
        assert sub is not None
        assert sub.person_id == res["person_id"]
        assert sub.member_count == 1


def test_enroll_validation_errors(uow):
    service = EnrollmentService(uow)

    # Missing name
    with pytest.raises(ValueError, match="Person name is required"):
        service.enroll_person(name="", face_ids=[1])

    # No samples or face_ids
    with pytest.raises(ValueError, match="At least one sample path or face ID"):
        service.enroll_person(name="Charlie")

    # Person not found
    with pytest.raises(ValueError, match="Person with ID 9999 not found"):
        service.enroll_person(name="Charlie", person_id=9999, face_ids=[1])


def test_enroll_existing_person_update(uow):
    with uow:
        p = Photo(file_path="dummy.jpg", file_hash="hash_update", status="active")
        uow.session.add(p)
        uow.session.flush()

        emb1 = Embedding(vector=np.ones(512, dtype=np.float32).tobytes(), dim=512)
        emb2 = Embedding(vector=(np.ones(512, dtype=np.float32) * 2).tobytes(), dim=512)
        uow.session.add_all([emb1, emb2])
        uow.session.flush()

        f1 = Face(
            photo_id=p.photo_id,
            bbox_x=0, bbox_y=0, bbox_w=50, bbox_h=50,
            detection_confidence=0.9, quality_score=0.9,
            embedding_id=emb1.embedding_id,
        )
        f2 = Face(
            photo_id=p.photo_id,
            bbox_x=0, bbox_y=0, bbox_w=50, bbox_h=50,
            detection_confidence=0.9, quality_score=0.9,
            embedding_id=emb2.embedding_id,
        )
        uow.session.add_all([f1, f2])
        uow.commit()

        f1_id, f2_id = f1.face_id, f2.face_id

    service = EnrollmentService(uow)
    # First enrollment
    res1 = service.enroll_person(name="David", face_ids=[f1_id])
    assert res1["samples_enrolled"] == 1
    pid = res1["person_id"]

    # Duplicate name should raise error when enrolling new
    with pytest.raises(ValueError, match="already exists"):
        service.enroll_person(name="David", face_ids=[f2_id])

    # Second enrollment targeting existing person_id
    res2 = service.enroll_person(name="David Updated", face_ids=[f2_id], person_id=pid)
    assert res2["person_id"] == pid
    assert res2["display_name"] == "David Updated"

    with uow:
        sub = uow.session.get(Subcluster, res2["primary_subcluster_id"])
        assert sub is not None
        assert sub.member_count == 2
        import json
        exemplars = json.loads(sub.exemplar_face_ids)
        assert set(exemplars) == {f1_id, f2_id}

