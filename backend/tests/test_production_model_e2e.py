"""Opt-in production-model integration flow.

Run explicitly with ``pytest -m production``; the normal unit suite remains
independent of the large local InsightFace weights.
"""

import json
import os
from pathlib import Path

import cv2
import numpy as np
import pytest
from skimage import data

from facevault.core.event_log_repo import EventLogRepository
from facevault.core.ingestion_service import IngestionService
from facevault.core.refinement_service import RefinementService
from facevault.core.undo_service import UndoService
from facevault.core.uow import UnitOfWork
from facevault.db.database import get_session, init_db
from facevault.db.models import Face, Person, Subcluster, SubclusterMember, StagingItem, Embedding
from facevault.engine.face_engine import FaceEngine
from facevault.engine.yolo_engine import YoloEngine
from facevault.service.backend_api import BackendApi


MODEL_DIR = Path.home() / ".insightface" / "models" / "buffalo_l"


@pytest.mark.production
@pytest.mark.skipif(not (MODEL_DIR / "w600k_r50.onnx").exists(), reason="InsightFace production weights are not installed")
@pytest.mark.skipif(os.environ.get("FACEVAULT_RUN_PRODUCTION_E2E") != "1", reason="opt-in production-model integration")
def test_production_models_ingest_refine_merge_undo(tmp_path):
    db_path = tmp_path / "production.sqlite"
    init_db(db_path)
    image = data.astronaut()
    image_paths = []
    for index in range(2):
        variant = image.copy()
        path = tmp_path / f"astronaut-{index}.png"
        cv2.imwrite(str(path), cv2.cvtColor(variant, cv2.COLOR_RGB2BGR))
        if index == 1:
            # Preserve identical decoded pixels while making the file hash
            # distinct, so ingestion exercises two records for one identity.
            path.write_bytes(path.read_bytes() + b"production-e2e-metadata")
        image_paths.append(path)

    face_engine = FaceEngine(backend="cpu")
    yolo_engine = YoloEngine()
    for path in image_paths:
        IngestionService(
            UnitOfWork(get_session),
            face_engine=face_engine,
            yolo_engine=yolo_engine,
        ).ingest_file(str(path), batch_id="production-e2e")

    session = get_session()
    try:
        faces = session.query(Face).order_by(Face.face_id).all()
        assert len(faces) == 2
        assert all(face.embedding_id is not None for face in faces)
        assert session.query(Embedding).count() == 2

        # Create two explicit identities from the two production embeddings so
        # refinement can exercise its person-merge suggestion path.
        original_sub = session.query(Subcluster).first()
        assert original_sub is not None
        second_member = session.query(SubclusterMember).filter_by(
            subcluster_id=original_sub.subcluster_id, face_id=faces[1].face_id
        ).one()
        session.delete(second_member)
        original_sub.member_count = 1
        source = session.get(Person, original_sub.person_id) if original_sub.person_id else None
        if source is None:
            source = Person(display_name="ProductionSource", status="active")
            session.add(source)
            session.flush()
            original_sub.person_id = source.person_id
            source.primary_subcluster_id = original_sub.subcluster_id
        target = Person(display_name="ProductionTarget", status="active")
        session.add(target)
        session.flush()
        split_sub = Subcluster(
            person_id=target.person_id,
            exemplar_face_ids=json.dumps([faces[1].face_id]),
            centroid_vector=session.get(Embedding, faces[1].embedding_id).vector,
            member_count=1,
            intra_mean=0.0,
            intra_std=0.0,
            status="active",
        )
        session.add(split_sub)
        session.flush()
        target.primary_subcluster_id = split_sub.subcluster_id
        session.add(SubclusterMember(
            subcluster_id=split_sub.subcluster_id,
            face_id=faces[1].face_id,
            distance_to_nearest_exemplar=0.0,
            assignment_method="test_setup",
        ))
        session.commit()
        embeddings = {
            face.face_id: np.frombuffer(session.get(Embedding, face.embedding_id).vector, dtype=np.float32).copy()
            for face in faces
        }
        source_id, target_id = source.person_id, target.person_id
    finally:
        session.close()

    RefinementService(get_session, max_workers=1).run(embeddings, request_id="production-refine")
    session = get_session()
    try:
        assert session.query(StagingItem).filter_by(item_type="suggested_person_merge").count() >= 1
    finally:
        session.close()

    response = BackendApi().merge_persons(source_id, target_id, "production-merge")
    assert response["success"] is True
    session = get_session()
    try:
        assert session.get(Person, source_id).status == "merged"
        UndoService(session, EventLogRepository(session)).undo_batch("production-merge")
        session.commit()
        assert session.get(Person, source_id).status == "active"
    finally:
        session.close()
