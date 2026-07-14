import pytest
import os
import json
import cv2
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.db.models import Base, Photo, Face, Body, Embedding, StagingItem, ModelVersion, EventLog
from facevault.core.uow import UnitOfWork
from facevault.core.ingestion_service import IngestionService
from facevault.engine.face_engine import FaceResult

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

def test_ingest_duplicate_file_is_skipped(session_factory, tmp_path):
    uow = UnitOfWork(session_factory)
    svc = IngestionService(uow)
    
    test_file = tmp_path / "test.jpg"
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.imwrite(str(test_file), img)
    
    # Ingest first time
    photo1 = svc.ingest_file(str(test_file))
    assert photo1 is not None
    
    # Ingest second time (same file content)
    photo2 = svc.ingest_file(str(test_file))
    assert photo2 is None # Skipped due to deduplication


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
    assert rebound is not None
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
    def __init__(self, faces, video_result=None):
        self._app = None
        self.faces = faces
        self.video_result = video_result
        self.initialized = False

    def initialize(self):
        self.initialized = True
        self._app = self

    def get(self, rgb):
        return self.faces

    def analyze_video(self, path):
        return self.video_result or FaceResult(has_face=False)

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

def test_ingest_image_extracts_faces_and_bodies(session_factory, tmp_path):
    # Create a 200x200 black image
    test_file = tmp_path / "test_image.jpg"
    img = np.zeros((200, 200, 3), dtype=np.uint8)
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
    photo = svc.ingest_file(str(test_file))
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
    assert model_ver.version_tag == "latest"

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

    # No staging item is created for a face discarded before quality scoring.
    staging_items = session.query(StagingItem).all()
    assert len(staging_items) == 0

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

    photo = service.ingest_file(str(video))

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
    assert session.query(EventLog).filter_by(event_type="video_ingested").count() == 1
    session.close()


from facevault.db.models import Subcluster, Person, SubclusterMember

def test_ingest_triggers_online_assignment(session_factory, tmp_path):
    # Setup mock image
    test_file = tmp_path / "test_ingest_assign.jpg"
    img = np.zeros((200, 200, 3), dtype=np.uint8)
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
    photo = svc.ingest_file(str(test_file))
    assert photo is not None

    # Verify that assignment has automatically created a Subcluster and Person
    session = session_factory()
    subs = session.query(Subcluster).all()
    assert len(subs) == 1
    assert subs[0].member_count == 1

    persons = session.query(Person).all()
    assert len(persons) == 1
    exemplar_ids = json.loads(subs[0].exemplar_face_ids)
    assert persons[0].display_name == f"Person_{exemplar_ids[0]}" # Based on format 'Person_{face_id}'

    # Check member linkage
    members = session.query(SubclusterMember).all()
    assert len(members) == 1
    session.close()

