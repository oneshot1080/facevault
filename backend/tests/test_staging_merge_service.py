import json
from datetime import datetime
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.uow import UnitOfWork
from facevault.core.staging_merge_service import StagingMergeService
from facevault.db.models import (
    Base,
    Person,
    Subcluster,
    SubclusterMember,
    Face,
    Photo,
    StagingItem,
    PhotoIdentityAssignment,
)


@pytest.fixture
def setup_merge():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    uow = UnitOfWork(factory)

    with uow:
        p = Person(display_name="Charlie", status="active")
        uow.session.add(p)
        uow.session.flush()

        photo1 = Photo(file_path="/photos/p1.jpg", file_hash="hash1", status="active")
        photo2 = Photo(file_path="/photos/p2.jpg", file_hash="hash2", status="active")
        uow.session.add_all([photo1, photo2])
        uow.session.flush()

        face1 = Face(photo_id=photo1.photo_id)
        face2 = Face(photo_id=photo2.photo_id)
        uow.session.add_all([face1, face2])
        uow.session.flush()

        s1 = Subcluster(
            person_id=None,
            status="active",
            member_count=1,
            exemplar_face_ids=json.dumps([face1.face_id]),
        )
        s2 = Subcluster(
            person_id=None,
            status="active",
            member_count=1,
            exemplar_face_ids=json.dumps([face2.face_id]),
        )
        uow.session.add_all([s1, s2])
        uow.session.flush()

        m1 = SubclusterMember(subcluster_id=s1.subcluster_id, face_id=face1.face_id)
        m2 = SubclusterMember(subcluster_id=s2.subcluster_id, face_id=face2.face_id)
        uow.session.add_all([m1, m2])

        stg1 = StagingItem(
            item_type="merge_suggestion",
            subcluster_id=s1.subcluster_id,
            review_state="pending",
            payload_json=json.dumps({"target_person_id": p.person_id}),
        )
        stg2 = StagingItem(
            item_type="merge_suggestion",
            subcluster_id=s2.subcluster_id,
            review_state="pending",
            payload_json=json.dumps({"target_person_id": p.person_id}),
        )
        uow.session.add_all([stg1, stg2])
        uow.commit()

        pid = p.person_id
        stg1_id = stg1.staging_id
        stg2_id = stg2.staging_id
        s1_id = s1.subcluster_id
        s2_id = s2.subcluster_id
        f1_id = face1.face_id
        f2_id = face2.face_id

    return uow, pid, stg1_id, stg2_id, s1_id, s2_id, f1_id, f2_id


def test_approve_and_dismiss_suggestions(setup_merge):
    uow, pid, stg1_id, stg2_id, s1_id, s2_id, f1_id, f2_id = setup_merge
    service = StagingMergeService(uow)

    # 1. Approve stg1
    res1 = service.approve_suggestion(stg1_id)
    assert res1["success"] is True

    with uow:
        s1 = uow.session.get(Subcluster, s1_id)
        assert s1.person_id == pid
        stg1 = uow.session.get(StagingItem, stg1_id)
        assert stg1.review_state == "approved"
        assert stg1.resolved_at is not None

        # Verify PhotoIdentityAssignment created for face1
        pia = uow.session.query(PhotoIdentityAssignment).filter_by(
            person_id=pid, face_id=f1_id
        ).first()
        assert pia is not None
        assert pia.evidence_type == "face"

    # 2. Dismiss stg2
    res2 = service.dismiss_suggestion(stg2_id)
    assert res2["success"] is True

    with uow:
        s2 = uow.session.get(Subcluster, s2_id)
        assert s2.person_id is None
        stg2 = uow.session.get(StagingItem, stg2_id)
        assert stg2.review_state == "dismissed"
        assert stg2.resolved_at is not None

        # Verify face2 has NO PhotoIdentityAssignment for pid
        pia2 = uow.session.query(PhotoIdentityAssignment).filter_by(
            person_id=pid, face_id=f2_id
        ).first()
        assert pia2 is None


def test_approve_all(setup_merge):
    uow, pid, stg1_id, stg2_id, s1_id, s2_id, f1_id, f2_id = setup_merge
    service = StagingMergeService(uow)

    res = service.approve_all()
    assert res["success"] is True
    assert res["approved_count"] == 2

    with uow:
        s1 = uow.session.get(Subcluster, s1_id)
        s2 = uow.session.get(Subcluster, s2_id)
        assert s1.person_id == pid
        assert s2.person_id == pid

        stg1 = uow.session.get(StagingItem, stg1_id)
        stg2 = uow.session.get(StagingItem, stg2_id)
        assert stg1.review_state == "approved"
        assert stg2.review_state == "approved"

        # Verify PhotoIdentityAssignment created for both faces
        pia1 = uow.session.query(PhotoIdentityAssignment).filter_by(
            person_id=pid, face_id=f1_id
        ).first()
        pia2 = uow.session.query(PhotoIdentityAssignment).filter_by(
            person_id=pid, face_id=f2_id
        ).first()
        assert pia1 is not None
        assert pia2 is not None


def test_invalid_suggestions(setup_merge):
    uow, pid, stg1_id, stg2_id, s1_id, s2_id, f1_id, f2_id = setup_merge
    service = StagingMergeService(uow)

    # Non-existent staging ID
    with pytest.raises(ValueError, match="not found"):
        service.approve_suggestion(99999)

    with pytest.raises(ValueError, match="not found"):
        service.dismiss_suggestion(99999)
