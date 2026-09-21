import json
import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.uow import UnitOfWork
from facevault.core.retroactive_matcher import RetroactiveMatcher
from facevault.db.models import Base, Person, Subcluster, SubclusterMember, Face, Embedding, Photo, StagingItem, PhotoIdentityAssignment


@pytest.fixture
def test_data():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    uow = UnitOfWork(factory)

    with uow:
        # 1. Target Person with primary subcluster vector [1, 0, 0, ...]
        person = Person(display_name="Bob", status="active")
        uow.session.add(person)
        uow.session.flush()

        v_person = np.zeros(512, dtype=np.float32)
        v_person[0] = 1.0

        sub_person = Subcluster(
            person_id=person.person_id,
            centroid_vector=v_person.tobytes(),
            exemplar_face_ids="[]",
            member_count=1,
            status="active",
        )
        uow.session.add(sub_person)
        uow.session.flush()
        person.primary_subcluster_id = sub_person.subcluster_id

        # Photo & Faces for candidate 1
        photo = Photo(file_path="cand1.jpg", file_hash="hash_cand1", status="active")
        uow.session.add(photo)
        uow.session.flush()

        emb_c1 = Embedding(vector=np.zeros(512, dtype=np.float32).tobytes(), dim=512)
        uow.session.add(emb_c1)
        uow.session.flush()

        f_c1 = Face(photo_id=photo.photo_id, bbox_x=0, bbox_y=0, bbox_w=10, bbox_h=10, embedding_id=emb_c1.embedding_id)
        uow.session.add(f_c1)
        uow.session.flush()

        # Candidate 1 (Tier 1: distance ~ 0.1 <= 0.35)
        # cos_sim = 0.9 => distance = 0.1
        v_cand1 = np.zeros(512, dtype=np.float32)
        v_cand1[0] = 0.9
        v_cand1[1] = np.sqrt(1 - 0.9**2)
        sub_c1 = Subcluster(person_id=None, centroid_vector=v_cand1.tobytes(), member_count=3, status="active")
        uow.session.add(sub_c1)
        uow.session.flush()

        sub_member = SubclusterMember(
            subcluster_id=sub_c1.subcluster_id,
            face_id=f_c1.face_id,
            distance_to_nearest_exemplar=0.05,
            assignment_method="auto",
        )
        uow.session.add(sub_member)

        # Candidate 2 (Tier 2: distance ~ 0.40 in (0.35, 0.45])
        # cos_sim = 0.6 => distance = 0.4
        v_cand2 = np.zeros(512, dtype=np.float32)
        v_cand2[0] = 0.6
        v_cand2[1] = np.sqrt(1 - 0.6**2)
        sub_c2 = Subcluster(person_id=None, centroid_vector=v_cand2.tobytes(), member_count=2, status="active")

        # Candidate 3 (Tier 3: distance ~ 0.80 > 0.45)
        # cos_sim = 0.2 => distance = 0.8
        v_cand3 = np.zeros(512, dtype=np.float32)
        v_cand3[0] = 0.2
        v_cand3[1] = np.sqrt(1 - 0.2**2)
        sub_c3 = Subcluster(person_id=None, centroid_vector=v_cand3.tobytes(), member_count=5, status="active")

        uow.session.add_all([sub_c2, sub_c3])
        uow.commit()

        pid = person.person_id
        c1_id = sub_c1.subcluster_id
        c2_id = sub_c2.subcluster_id
        c3_id = sub_c3.subcluster_id
        f1_id = f_c1.face_id

    return uow, pid, c1_id, c2_id, c3_id, f1_id


def test_retroactive_matcher_triage(test_data):
    uow, pid, c1_id, c2_id, c3_id, f1_id = test_data

    matcher = RetroactiveMatcher(uow)
    results = matcher.match_and_triage(pid)

    assert c1_id in results["auto_merged_subclusters"]
    assert c2_id in results["suggested_subclusters"]
    assert c3_id not in results["auto_merged_subclusters"]
    assert c3_id not in results["suggested_subclusters"]
    assert results["total_scanned"] == 3

    with uow:
        # Verify Tier 1 auto-merge
        sub1 = uow.session.get(Subcluster, c1_id)
        assert sub1.person_id == pid

        # Verify PhotoIdentityAssignment created for sub1 member face
        pia = uow.session.query(PhotoIdentityAssignment).filter_by(face_id=f1_id, person_id=pid).first()
        assert pia is not None
        assert pia.assignment_method == "retroactive_auto_merge"
        assert pia.authority == "auto"

        # Verify Tier 2 staging item created
        stg = uow.session.query(StagingItem).filter_by(subcluster_id=c2_id, item_type="merge_suggestion").first()
        assert stg is not None
        assert stg.review_state == "pending"
        payload = json.loads(stg.payload_json)
        assert payload["target_person_id"] == pid
        assert 0.35 < payload["distance"] <= 0.45

        # Verify Tier 3 untouched
        sub3 = uow.session.get(Subcluster, c3_id)
        assert sub3.person_id is None


def test_retroactive_matcher_edge_cases():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    uow = UnitOfWork(factory)

    matcher = RetroactiveMatcher(uow)
    # Non-existent person
    res_none = matcher.match_and_triage(9999)
    assert res_none["auto_merged_subclusters"] == []
    assert res_none["suggested_subclusters"] == []
    assert res_none["total_scanned"] == 0

    # Person with no primary subcluster
    with uow:
        p = Person(display_name="Ghost", status="active")
        uow.session.add(p)
        uow.commit()
        pid = p.person_id

    res_noprimary = matcher.match_and_triage(pid)
    assert res_noprimary["auto_merged_subclusters"] == []
    assert res_noprimary["suggested_subclusters"] == []
    assert res_noprimary["total_scanned"] == 0
