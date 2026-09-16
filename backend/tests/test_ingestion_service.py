import pytest
import os
import json
from pathlib import Path
import cv2
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.db.models import AppConfig, Base, Photo, Face, Body, Embedding, StagingItem, ModelVersion, EventLog
from facevault.core.uow import UnitOfWork
from facevault.core.ingestion_service import IngestionService, IngestDisposition, IngestResult
from facevault.core.staging_allocation_service import StagingAllocationService
from facevault.engine.face_engine import FaceResult

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


def _make_textured_image(height=200, width=200):
    return np.random.RandomState(42).randint(0, 256, (height, width, 3), dtype=np.uint8)


def test_ingest_duplicate_file_is_skipped(session_factory, tmp_path):
    uow = UnitOfWork(session_factory)
    svc = IngestionService(uow)
    
    test_file = tmp_path / "test.jpg"
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.imwrite(str(test_file), img)
    
    # Ingest first time
    first = svc.ingest_file(str(test_file))
    assert isinstance(first, IngestResult)
    assert first.disposition is IngestDisposition.INGESTED
    assert first.photo is not None
    assert first.photo.file_path == str(test_file)
    assert test_file.is_file()

    # Re-ingest the same file path is skipped
    second = svc.ingest_file(str(test_file))
    assert second.disposition is IngestDisposition.SKIPPED
    assert second.reason == "existing_path"
    assert second.photo is None


def test_ingest_file_does_not_allocate_physical_file(session_factory, tmp_path):
    uow = UnitOfWork(session_factory)
    svc = IngestionService(uow)
    source = tmp_path / "source.jpg"
    cv2.imwrite(str(source), np.zeros((20, 20, 3), dtype=np.uint8))
    result = svc.ingest_file(str(source))
    assert result.disposition is IngestDisposition.INGESTED
    assert result.photo is not None
    assert source.is_file()
    assert result.photo.file_path == str(source)


def test_ingest_new_image_returns_ingested_result(session_factory, tmp_path):
    path = tmp_path / "new.jpg"
    cv2.imwrite(str(path), np.zeros((20, 20, 3), dtype=np.uint8))
    result = IngestionService(UnitOfWork(session_factory)).ingest_file(str(path))
    assert isinstance(result, IngestResult)
    assert result.disposition is IngestDisposition.INGESTED
    assert result.photo is not None
    assert result.reason == "new_file"


def test_ingest_missing_source_returns_structured_corrupt_result(session_factory, tmp_path):
    result = IngestionService(UnitOfWork(session_factory)).ingest_file(str(tmp_path / "missing.jpg"))
    assert result.photo is None
    assert result.disposition is IngestDisposition.CORRUPT
    assert result.reason.startswith("source_unavailable")


def test_ingest_existing_hash_returns_skipped_result(session_factory, tmp_path):
    source = tmp_path / "source.jpg"
    duplicate = tmp_path / "duplicate.jpg"
    image = np.zeros((20, 20, 3), dtype=np.uint8)
    cv2.imwrite(str(source), image)
    cv2.imwrite(str(duplicate), image)
    service = IngestionService(UnitOfWork(session_factory))
    service.ingest_file(str(source))
    result = service.ingest_file(str(duplicate))
    assert result.disposition is IngestDisposition.SKIPPED
    assert result.reason == "existing_hash"
    assert result.photo is None


def test_force_reprocess_replaces_photo_and_logs_event(session_factory, tmp_path):
    path = tmp_path / "force.jpg"
    cv2.imwrite(str(path), np.zeros((20, 20, 3), dtype=np.uint8))
    service = IngestionService(UnitOfWork(session_factory))
    first = service.ingest_file(str(path), batch_id="first")
    forced = service.ingest_file(first.photo.file_path, batch_id="rescan", force_reprocess=True)

    assert forced.disposition is IngestDisposition.INGESTED
    assert forced.photo is not None
    session = session_factory()
    assert session.query(Photo).count() == 1
    assert session.query(Face).filter_by(photo_id=forced.photo.photo_id).count() == 0
    event = session.query(EventLog).filter_by(event_type="photo_force_rescanned").one()
    payload = json.loads(event.after_state)
    assert event.batch_id == "rescan"
    assert payload["old_photo_id"] == first.photo.photo_id
    assert payload["replacement_photo_id"] == forced.photo.photo_id
    session.close()


def test_force_reprocess_decode_failure_preserves_existing_photo(session_factory, tmp_path):
    path = tmp_path / "force-broken.jpg"
    cv2.imwrite(str(path), np.zeros((20, 20, 3), dtype=np.uint8))
    service = IngestionService(UnitOfWork(session_factory))
    first = service.ingest_file(str(path))
    Path(first.photo.file_path).write_bytes(b"not-an-image")

    result = service.ingest_file(first.photo.file_path, force_reprocess=True)

    assert result.disposition is IngestDisposition.CORRUPT
    assert result.reason == "decoder_failed_preserved_existing"
    session = session_factory()
    assert session.get(Photo, first.photo.photo_id) is not None
    assert session.query(Photo).count() == 1
    session.close()


def test_ingest_corrupt_image_returns_corrupt_result(session_factory, tmp_path):
    path = tmp_path / "broken.jpg"
    path.write_bytes(b"not-an-image")
    result = IngestionService(UnitOfWork(session_factory)).ingest_file(str(path))
    assert result.disposition is IngestDisposition.CORRUPT
    assert result.reason == "decoder_failed"
    assert result.photo is not None
    assert result.photo.status == "corrupt"


def test_ingest_rebinds_a_missing_duplicate_photo_path(session_factory, tmp_path):
    source = tmp_path / "source.jpg"
    cv2.imwrite(str(source), np.zeros((20, 20, 3), dtype=np.uint8))
    stale_path = tmp_path / "missing.jpg"
    uow = UnitOfWork(session_factory)
    svc = IngestionService(uow)

    session = session_factory()
    photo = Photo(
        file_path=str(stale_path),
        file_hash=svc._hash_file(str(source)),
        status="active",
    )
    session.add(photo)
    session.commit()
    photo_id = photo.photo_id

    rebound = svc.ingest_file(str(source))

    session.expire_all()
    assert rebound.disposition is IngestDisposition.INGESTED
    assert rebound.reason == "rebound_missing_path"
    assert rebound.photo is not None
    assert session.get(Photo, photo_id).file_path == str(source)
    assert session.query(Photo).count() == 1
    session.close()

class MockFace:
    def __init__(self, bbox, det_score, pose, embedding):
        self.bbox = bbox
        self.det_score = det_score
        self.pose = np.array(pose)
        self.embedding = np.array(embedding)

class MockFaceEngine:
    def __init__(self, faces, video_result=None, video_faces=None):
        self._app = None
        self.faces = faces
        self.video_result = video_result
        self.video_faces = video_faces
        self.initialized = False
        self.received_bgr = []

    def initialize(self):
        self.initialized = True
        self._app = self

    def get(self, rgb):
        return self.faces

    def detect_faces(self, image_bgr):
        self.received_bgr.append(image_bgr.copy())
        return self.faces

    def analyze_video(self, path):
        if self.video_faces:
            return self.video_faces[0]
        return self.video_result or FaceResult(has_face=False)

    def analyze_video_faces(self, path):
        if self.video_faces is not None:
            return self.video_faces
        if self.video_result:
            return [self.video_result]
        return [FaceResult(has_face=False)]

class MockYoloEngine:
    def __init__(self, bodies):
        self.model = None
        self.bodies = bodies
        self.initialized = False

    def initialize(self):
        self.initialized = True
        self.model = self

    def detect_bodies(self, image):
        return self.bodies


def test_force_reprocess_rebuilds_face_embedding_graph(session_factory, tmp_path):
    path = tmp_path / "force-face.jpg"
    cv2.imwrite(str(path), _make_textured_image(200, 200))
    face = MockFace((50, 50, 100, 100), 0.99, (0.0, 0.0, 0.0), np.ones(512, dtype=np.float32))
    service = IngestionService(UnitOfWork(session_factory), face_engine=MockFaceEngine([face]))
    first = service.ingest_file(str(path))
    forced = service.ingest_file(first.photo.file_path, batch_id="force-face", force_reprocess=True)
    session = session_factory()
    assert session.query(Photo).count() == 1
    assert session.query(Face).filter_by(photo_id=forced.photo.photo_id).count() == 1
    assert session.query(Embedding).count() == 1
    assert session.query(EventLog).filter_by(event_type="photo_force_rescanned").one().batch_id == "force-face"
    session.close()


def test_force_reprocess_video_replaces_and_logs(session_factory, tmp_path):
    path = tmp_path / "force.mp4"
    path.write_bytes(b"video-content")
    result = FaceResult(has_face=True, embedding=np.ones(512, dtype=np.float32), bbox=(1, 2, 10, 20), det_score=0.9, face_count=1)
    service = IngestionService(UnitOfWork(session_factory), face_engine=MockFaceEngine([], video_result=result))
    first = service.ingest_file(str(path))
    session = session_factory()
    managed_path = session.query(Photo).one().file_path
    session.close()
    forced = service.ingest_file(managed_path, batch_id="force-video", force_reprocess=True)
    session = session_factory()
    assert forced.disposition is IngestDisposition.INGESTED
    assert session.query(Photo).count() == 1
    event = session.query(EventLog).filter_by(event_type="photo_force_rescanned").one()
    assert event.batch_id == "force-video"
    assert json.loads(event.after_state)["old_photo_id"] is not None
    session.close()

def test_ingest_image_extracts_faces_and_bodies(session_factory, tmp_path):
    test_file = tmp_path / "test_image.jpg"
    img = _make_textured_image(200, 200)
    cv2.imwrite(str(test_file), img)

    # 1. High-quality face (large bbox, pose at 0)
    # scale score: (50*50)/(200*200) * 10 = 0.625 -> scale score = 0.625
    # pose score: 1.0 (pose = (0, 0))
    # quality score: 0.2 * 0.625 + 0.3 * 1.0 = 0.425 >= 0.3
    hq_face = MockFace(
        bbox=(50, 50, 100, 100),
        det_score=0.95,
        pose=(0.0, 0.0, 0.0),
        embedding=np.ones((512,), dtype=np.float32) * 0.5
    )

    # 2. Low-quality face (tiny bbox, extreme pose)
    # scale score: (1*1)/(200*200) * 10 = 0.00025
    # pose score: 0.0 (pose = (45, 0))
    # quality score: 0.2 * 0.00025 + 0.3 * 0.0 = 0.00005 < 0.3
    lq_face = MockFace(
        bbox=(10, 10, 11, 11),
        det_score=0.45,
        pose=(45.0, 0.0, 0.0),
        embedding=np.ones((512,), dtype=np.float32) * 0.1
    )

    # 3. Two bodies.
    # Body 1 overlaps with hq_face (IoU ~ 0.69 > 0.3)
    # Body 2 overlaps with lq_face (IoU = 1.0 > 0.3)
    bodies = [
        (45, 45, 105, 105, 0.88),
        (10, 10, 11, 11, 0.50)
    ]

    face_engine = MockFaceEngine([hq_face, lq_face])
    yolo_engine = MockYoloEngine(bodies)

    uow = UnitOfWork(session_factory)
    svc = IngestionService(uow, face_engine=face_engine, yolo_engine=yolo_engine)

    # Verify that initialization was called on engines
    assert face_engine.initialized is True
    assert yolo_engine.initialized is True

    # Ingest photo
    photo = svc.ingest_file(str(test_file)).photo
    assert photo is not None

    # Verify records in database inside a session
    session = session_factory()
    
    photo_db = session.query(Photo).first()
    assert photo_db is not None
    assert photo_db.width == 200
    assert photo_db.height == 200
    assert photo_db.status == "active"

    # Verify model version was created
    model_ver = session.query(ModelVersion).first()
    assert model_ver is not None
    assert model_ver.model_name == "buffalo_l"
    assert model_ver.version_tag == "bgr-v1"

    # Verify faces below the detection-confidence floor are discarded
    faces = session.query(Face).order_by(Face.face_id).all()
    assert len(faces) == 1

    # First face (hq_face)
    f1 = faces[0]
    assert f1.photo_id == photo_db.photo_id
    assert f1.bbox_x == 50.0
    assert f1.bbox_y == 50.0
    assert f1.bbox_w == 50.0
    assert f1.bbox_h == 50.0
    assert f1.detection_confidence == 0.95
    assert f1.quality_score >= 0.3
    assert f1.embedding_id is not None
    assert f1.model_version_id == model_ver.model_version_id

    # Verify embedding of f1
    emb1 = session.query(Embedding).filter_by(embedding_id=f1.embedding_id).first()
    assert emb1 is not None
    vector_data = np.frombuffer(emb1.vector, dtype=np.float32)
    assert np.allclose(vector_data, np.ones((512,), dtype=np.float32) * 0.5)

    # Accepted unmatched faces are grouped in Staging for later bulk resolution.
    staging_items = session.query(StagingItem).all()
    assert len(staging_items) == 1
    assert staging_items[0].item_type == "unidentified_group"

    # Verify bodies and linking
    bodies_db = session.query(Body).order_by(Body.body_id).all()
    assert len(bodies_db) == 2
    
    # Body 1 should be linked to Face 1
    assert bodies_db[0].photo_id == photo_db.photo_id
    assert bodies_db[0].linked_face_id == f1.face_id

    # Body 2 has no linked face because its low-confidence face was discarded.
    assert bodies_db[1].photo_id == photo_db.photo_id
    assert bodies_db[1].linked_face_id is None

    # Verify Event log record
    events = session.query(EventLog).filter_by(event_type="photo_ingested").all()
    assert len(events) == 1
    assert events[0].event_type == "photo_ingested"
    assert events[0].target_type == "photo"
    assert events[0].target_id == photo_db.photo_id
    assert session.query(EventLog).filter_by(event_type="face_discarded_detection").count() == 1
    
    session.close()


def test_ingest_pairs_accepted_face_with_its_detector_after_low_confidence_rejection(session_factory, tmp_path):
    test_file = tmp_path / "filtered-first.jpg"
    cv2.imwrite(str(test_file), _make_textured_image(200, 200))
    rejected = MockFace(
        bbox=(5, 5, 25, 25), det_score=0.1, pose=(0.0, 0.0, 0.0),
        embedding=np.zeros((512,), dtype=np.float32),
    )
    accepted_embedding = np.zeros((512,), dtype=np.float32)
    accepted_embedding[7] = 1.0
    accepted = MockFace(
        bbox=(80, 80, 150, 150), det_score=0.95, pose=(0.0, 0.0, 0.0),
        embedding=accepted_embedding,
    )
    session = session_factory()
    known_person = Person(display_name="Known", status="active")
    exemplar_photo = Photo(file_path="known.jpg", file_hash="known-hash", status="active")
    session.add_all([known_person, exemplar_photo])
    session.flush()
    model_version = ModelVersion(model_name="buffalo_l", version_tag="bgr-v1", dim=len(accepted_embedding))
    session.add(model_version)
    session.flush()
    exemplar_embedding = Embedding(
        vector=accepted_embedding.tobytes(), dim=len(accepted_embedding),
        model_version_id=model_version.model_version_id,
    )
    session.add(exemplar_embedding)
    session.flush()
    exemplar_face = Face(
        photo_id=exemplar_photo.photo_id, embedding_id=exemplar_embedding.embedding_id,
        model_version_id=model_version.model_version_id,
    )
    session.add(exemplar_face)
    session.flush()
    known_subcluster = Subcluster(
        person_id=known_person.person_id,
        exemplar_face_ids=json.dumps([exemplar_face.face_id]),
        centroid_vector=accepted_embedding.tobytes(),
        member_count=1,
        intra_mean=0.0,
        intra_std=0.0,
        status="active",
    )
    session.add(known_subcluster)
    session.commit()
    known_subcluster_id = known_subcluster.subcluster_id
    session.close()
    service = IngestionService(
        UnitOfWork(session_factory),
        face_engine=MockFaceEngine([rejected, accepted]),
        yolo_engine=MockYoloEngine([(80, 80, 150, 150, 0.9)]),
    )

    ingested = service.ingest_file(str(test_file))
    assert ingested.photo is not None
    assert test_file.exists()

    session = session_factory()
    ingested_photo = session.get(Photo, ingested.photo.photo_id)
    face = session.query(Face).filter_by(photo_id=ingested_photo.photo_id).one()
    body = session.query(Body).one()
    stored_embedding = session.get(Embedding, face.embedding_id)
    assert (face.bbox_x, face.bbox_y, face.bbox_w, face.bbox_h) == (80.0, 80.0, 70.0, 70.0)
    assert body.linked_face_id == face.face_id
    assert np.allclose(np.frombuffer(stored_embedding.vector, dtype=np.float32), accepted_embedding)
    assignment = session.query(SubclusterMember).filter_by(face_id=face.face_id).one()
    assert assignment.subcluster_id == known_subcluster_id
    assert session.query(Subcluster).count() == 1
    assert session.get(Subcluster, known_subcluster_id).member_count == 2
    assert session.query(Person).count() == 1
    session.close()


def test_ingest_video_persists_one_representative_face(session_factory, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video-content")
    embedding = np.ones((512,), dtype=np.float32)
    face_engine = MockFaceEngine(
        [],
        video_result=FaceResult(
            has_face=True,
            embedding=embedding,
            bbox=(10, 20, 70, 100),
            det_score=0.95,
            face_count=4,
        ),
    )
    service = IngestionService(UnitOfWork(session_factory), face_engine=face_engine)

    photo = service.ingest_file(str(video)).photo

    session = session_factory()
    photo_db = session.query(Photo).one()
    face = session.query(Face).one()
    stored_embedding = session.get(Embedding, face.embedding_id)
    assert photo is not None
    assert photo_db.status == "active"
    assert session.query(Photo).count() == 1
    assert face.photo_id == photo_db.photo_id
    assert (face.bbox_x, face.bbox_y, face.bbox_w, face.bbox_h) == (10.0, 20.0, 60.0, 80.0)
    assert np.allclose(np.frombuffer(stored_embedding.vector, dtype=np.float32), embedding)
    assert session.get(ModelVersion, face.model_version_id).version_tag == "bgr-v1"
    assert session.query(EventLog).filter_by(event_type="video_ingested").count() == 1
    session.close()


def test_ingest_video_persists_multiple_identities(session_factory, tmp_path):
    video = tmp_path / "multi.mp4"
    video.write_bytes(b"video-content")
    v1 = np.zeros(512, dtype=np.float32); v1[0] = 1.0
    v2 = np.zeros(512, dtype=np.float32); v2[1] = 1.0
    res1 = FaceResult(
        has_face=True,
        embedding=v1,
        bbox=(10, 20, 70, 100),
        det_score=0.95,
        face_count=5,
        quality_score=0.85,
        pose_yaw=2.0,
        pose_pitch=3.0,
    )
    res2 = FaceResult(
        has_face=True,
        embedding=v2,
        bbox=(80, 20, 140, 100),
        det_score=0.90,
        face_count=6,
        quality_score=0.75,
        pose_yaw=-1.0,
        pose_pitch=4.0,
    )
    face_engine = MockFaceEngine([], video_faces=[res1, res2])
    service = IngestionService(UnitOfWork(session_factory), face_engine=face_engine)

    photo = service.ingest_file(str(video)).photo

    session = session_factory()
    faces = session.query(Face).filter_by(photo_id=photo.photo_id).order_by(Face.face_id).all()
    assert len(faces) == 2
    assert faces[0].quality_score == pytest.approx(0.85)
    assert faces[1].quality_score == pytest.approx(0.75)
    assert faces[0].pose_yaw == pytest.approx(2.0)
    assert faces[1].pose_yaw == pytest.approx(-1.0)
    assert session.query(Embedding).count() == 2
    assert session.query(SubclusterMember).count() == 2
    session.close()


def test_ingest_forwards_decoded_bgr_to_face_engine(session_factory, tmp_path):
    image_bgr = np.full((200, 200, 3), (11, 22, 33), dtype=np.uint8)
    path = tmp_path / "bgr.png"
    cv2.imwrite(str(path), image_bgr)
    face = MockFace(
        bbox=(50, 50, 150, 150), det_score=0.99, pose=(0.0, 0.0, 0.0),
        embedding=np.ones(512, dtype=np.float32),
    )
    face_engine = MockFaceEngine([face])

    IngestionService(UnitOfWork(session_factory), face_engine=face_engine).ingest_file(str(path))

    assert len(face_engine.received_bgr) == 1
    assert np.array_equal(face_engine.received_bgr[0], image_bgr)


def test_ingest_image_stores_insightface_pose_correctly(session_factory, tmp_path):
    path = tmp_path / "pose_test.jpg"
    img = _make_textured_image(200, 200)
    cv2.imwrite(str(path), img)

    # InsightFace convention: [pitch, yaw, roll]
    pitch_val = 14.5
    yaw_val = -22.0
    roll_val = 5.0
    mock_pose = [pitch_val, yaw_val, roll_val]

    face = MockFace(
        bbox=(50, 50, 150, 150),
        det_score=0.98,
        pose=mock_pose,
        embedding=np.ones(512, dtype=np.float32)
    )
    service = IngestionService(UnitOfWork(session_factory), face_engine=MockFaceEngine([face]))
    res = service.ingest_file(str(path))

    session = session_factory()
    stored_face = session.query(Face).filter_by(photo_id=res.photo.photo_id).one()
    assert stored_face.pose_pitch == pytest.approx(pitch_val)
    assert stored_face.pose_yaw == pytest.approx(yaw_val)
    session.close()


def test_ingest_creates_bgr_version_and_deprecates_active_predecessor(session_factory, tmp_path):
    path = tmp_path / "versioned.png"
    cv2.imwrite(str(path), _make_textured_image(200, 200))
    session = session_factory()
    old_version = ModelVersion(model_name="buffalo_l", version_tag="latest", dim=512)
    session.add(old_version)
    session.commit()
    old_model_version_id = old_version.model_version_id
    session.close()
    face = MockFace(
        bbox=(50, 50, 150, 150), det_score=0.99, pose=(0.0, 0.0, 0.0),
        embedding=np.ones(512, dtype=np.float32),
    )

    IngestionService(UnitOfWork(session_factory), face_engine=MockFaceEngine([face])).ingest_file(str(path))

    session = session_factory()
    assert session.get(ModelVersion, old_model_version_id).deprecated_at is not None
    assert session.query(ModelVersion).filter_by(model_name="buffalo_l", version_tag="bgr-v1").one()
    session.close()


from facevault.db.models import Subcluster, Person, SubclusterMember

def test_ingest_triggers_online_assignment(session_factory, tmp_path):
    # Setup mock image
    test_file = tmp_path / "test_ingest_assign.jpg"
    img = _make_textured_image(200, 200)
    cv2.imwrite(str(test_file), img)

    # Face embedding
    face_emb = np.zeros((512,), dtype=np.float32)
    face_emb[0] = 1.0

    # Face that is high quality
    hq_face = MockFace(
        bbox=(50, 50, 100, 100),
        det_score=0.99,
        pose=(0.0, 0.0, 0.0),
        embedding=face_emb
    )

    face_engine = MockFaceEngine([hq_face])
    yolo_engine = MockYoloEngine([])

    uow = UnitOfWork(session_factory)
    svc = IngestionService(uow, face_engine=face_engine, yolo_engine=yolo_engine)

    # Run ingestion
    photo = svc.ingest_file(str(test_file)).photo
    assert photo is not None

    # Verify that assignment has automatically created an unidentified group.
    session = session_factory()
    subs = session.query(Subcluster).all()
    assert len(subs) == 1
    assert subs[0].member_count == 1

    assert session.query(Person).count() == 0
    staging = session.query(StagingItem).all()
    assert len(staging) == 1
    assert staging[0].item_type == "unidentified_group"

    # Check member linkage
    members = session.query(SubclusterMember).all()
    assert len(members) == 1
    session.close()


def test_ingest_allocates_confirmed_photo_immediately(session_factory, tmp_path):
    source = tmp_path / "confirmed.jpg"
    cv2.imwrite(str(source), _make_textured_image(200, 200))
    embedding = np.zeros(512, dtype=np.float32)
    embedding[0] = 1.0
    session = session_factory()
    session.add(AppConfig(key="output_dir", value=str(tmp_path / "organized")))
    person = Person(display_name="Nhung", status="active")
    known_photo = Photo(file_path="known.jpg", file_hash="known-hash", status="active")
    session.add_all([person, known_photo])
    session.flush()
    model_version = ModelVersion(model_name="buffalo_l", version_tag="bgr-v1", dim=len(embedding))
    session.add(model_version)
    session.flush()
    known_embedding = Embedding(
        vector=embedding.tobytes(), dim=len(embedding), model_version_id=model_version.model_version_id,
    )
    session.add(known_embedding)
    session.flush()
    known_face = Face(
        photo_id=known_photo.photo_id, embedding_id=known_embedding.embedding_id,
        model_version_id=model_version.model_version_id,
    )
    session.add(known_face)
    session.flush()
    group = Subcluster(
        person_id=person.person_id, exemplar_face_ids=json.dumps([known_face.face_id]),
        centroid_vector=embedding.tobytes(), member_count=1, intra_mean=0.0, intra_std=0.0, status="active",
    )
    session.add(group)
    session.commit()
    session.close()

    detected = MockFace((50, 50, 150, 150), 0.99, (0.0, 0.0, 0.0), embedding)
    result = IngestionService(UnitOfWork(session_factory), face_engine=MockFaceEngine([detected])).ingest_file(str(source))

    assert result.disposition is IngestDisposition.INGESTED
    session = session_factory()
    allocator = StagingAllocationService(session, tmp_path / "organized")
    alloc_res = allocator.allocate_photo(result.photo.photo_id)
    session.commit()
    allocator.complete_allocations([alloc_res])
    session.close()
    assert (tmp_path / "organized" / "Nhung" / "confirmed.jpg").is_file()


def test_ingest_allocates_confirmed_face_and_stages_unresolved_face(session_factory, tmp_path):
    source = tmp_path / "mixed.jpg"
    cv2.imwrite(str(source), _make_textured_image(240, 240))
    known = np.zeros(512, dtype=np.float32); known[0] = 1.0
    unknown = np.zeros(512, dtype=np.float32); unknown[1] = 1.0
    session = session_factory()
    session.add(AppConfig(key="output_dir", value=str(tmp_path / "organized")))
    person = Person(display_name="Nhung", status="active")
    known_photo = Photo(file_path="known.jpg", file_hash="known-mixed", status="active")
    session.add_all([person, known_photo]); session.flush()
    model_version = ModelVersion(model_name="buffalo_l", version_tag="bgr-v1", dim=512)
    session.add(model_version); session.flush()
    emb = Embedding(vector=known.tobytes(), dim=512, model_version_id=model_version.model_version_id); session.add(emb); session.flush()
    face = Face(photo_id=known_photo.photo_id, embedding_id=emb.embedding_id, model_version_id=model_version.model_version_id); session.add(face); session.flush()
    session.add(Subcluster(person_id=person.person_id, exemplar_face_ids=json.dumps([face.face_id]),
                           centroid_vector=known.tobytes(), member_count=1, intra_mean=0.0, intra_std=0.0, status="active"))
    session.commit(); session.close()
    detected = [MockFace((20, 20, 100, 100), .99, (0, 0, 0), known),
                MockFace((120, 20, 200, 100), .99, (0, 0, 0), unknown)]
    result = IngestionService(UnitOfWork(session_factory), face_engine=MockFaceEngine(detected)).ingest_file(str(source))
    assert result.disposition is IngestDisposition.INGESTED
    session = session_factory()
    allocator = StagingAllocationService(session, tmp_path / "organized")
    alloc_res = allocator.allocate_photo(result.photo.photo_id)
    session.commit()
    allocator.complete_allocations([alloc_res])
    session.close()
    assert (tmp_path / "organized" / "Nhung" / "mixed.jpg").is_file()
    session = session_factory()
    assert session.query(StagingItem).filter_by(item_type="unidentified_group", resolved_at=None).count() == 1
    session.close()


def test_force_rescan_keeps_unresolved_case_with_changed_tag(session_factory, tmp_path):
    path = tmp_path / "pending.jpg"; cv2.imwrite(str(path), _make_textured_image(200, 200))
    service = IngestionService(UnitOfWork(session_factory), face_engine=MockFaceEngine([
        MockFace((50, 50, 150, 150), .99, (0, 0, 0), np.ones(512, dtype=np.float32))]))
    first = service.ingest_file(str(path))
    session = session_factory(); stored_photo = session.get(Photo, first.photo.photo_id)
    rescan_path = stored_photo.file_path
    item = session.query(StagingItem).filter_by(photo_id=first.photo.photo_id).first()
    if item is None:
        item = StagingItem(item_type="unidentified_group", photo_id=first.photo.photo_id, payload_json=json.dumps({"photo_id": first.photo.photo_id}))
        session.add(item); session.commit()
    item_id = item.staging_id; session.close()
    service.ingest_file(str(rescan_path), force_reprocess=True)
    session = session_factory(); stored = session.get(StagingItem, item_id)
    assert stored.resolved_at is None
    assert "scan_result_changed" in json.loads(stored.tags_json)
    session.close()

