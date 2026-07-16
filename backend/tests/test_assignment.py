import pytest
import json
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, Photo, Face, Subcluster, Person, StagingItem, EventLog, SubclusterMember
from facevault.core.uow import UnitOfWork
from facevault.core.assignment import assign_face_to_subclusters

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

def test_assign_to_existing_subcluster(session_factory):
    uow = UnitOfWork(session_factory)
    
    # 1. Setup existing subcluster
    with uow:
        # Create a Person and a Subcluster with an exemplar
        person = Person(display_name="Test Person", status="active")
        uow.session.add(person)
        uow.session.flush()
        
        # Vector embedding of 512 dimensions (all zeros with one 1.0)
        vec = np.zeros(512, dtype=np.float32)
        vec[0] = 1.0
        
        sub = Subcluster(
            person_id=person.person_id,
            exemplar_face_ids=json.dumps([1]),
            centroid_vector=vec.tobytes(),
            member_count=1,
            intra_mean=0.1,
            intra_std=0.01,
            status="active"
        )
        uow.session.add(sub)
        uow.session.commit()

    # 2. Assign close embedding -> auto assign
    close_vec = np.zeros(512, dtype=np.float32)
    close_vec[0] = 0.99
    close_vec[1] = 0.01
    
    with uow:
        # Load subcluster and mock its exemplars
        sub_list = uow.session.query(Subcluster).all()
        # Mock the loaded exemplars list (we will map it in assign_face_to_subclusters)
        assign_face_to_subclusters(uow, face_id=2, embedding=close_vec, subclusters_with_exemplars=[(sub_list[0], [vec])])
        uow.commit()
        
    # Verify auto assignment
    session = session_factory()
    members = session.query(SubclusterMember).all()
    assert len(members) == 1
    assert members[0].face_id == 2
    assert members[0].assignment_method == "auto"
    
    # Verify EventLog entry
    logs = session.query(EventLog).filter_by(event_type="auto_assign_face").all()
    assert len(logs) == 1
    session.close()

def test_assign_to_staging_uncertain_face(session_factory):
    uow = UnitOfWork(session_factory)
    
    # Setup existing subcluster
    with uow:
        person = Person(display_name="Test Person", status="active")
        uow.session.add(person)
        uow.session.flush()

        # Uncertain assignments now create typed staging records linked to the
        # source photo; provide the minimal relational fixture required by that
        # contract instead of relying on a dangling face id.
        photo = Photo(file_path="uncertain.jpg", file_hash="uncertain-hash", status="active")
        uow.session.add(photo)
        uow.session.flush()
        uow.session.add(Face(face_id=3, photo_id=photo.photo_id))
        
        vec = np.zeros(512, dtype=np.float32)
        vec[0] = 1.0
        
        sub = Subcluster(
            person_id=person.person_id,
            exemplar_face_ids=json.dumps([1]),
            centroid_vector=vec.tobytes(),
            member_count=1,
            intra_mean=0.1,
            intra_std=0.01,
            status="active"
        )
        uow.session.add(sub)
        uow.session.commit()

    # Dynamic threshold = 0.32 (since member_count < 5). Review margin is 0.08.
    # We want a distance in range (0.32, 0.40].
    # Cosine distance = 1 - cos(a,b). Let's design a vector with cosine distance = 0.35
    # cos(a,b) = 0.65.
    uncertain_vec = np.zeros(512, dtype=np.float32)
    uncertain_vec[0] = 0.65
    uncertain_vec[1] = np.sqrt(1 - 0.65**2)
    
    with uow:
        sub_list = uow.session.query(Subcluster).all()
        assign_face_to_subclusters(uow, face_id=3, embedding=uncertain_vec, subclusters_with_exemplars=[(sub_list[0], [vec])])
        uow.commit()
        
    # Verify staged item created
    session = session_factory()
    staged = session.query(StagingItem).all()
    assert len(staged) == 1
    assert staged[0].item_type == "uncertain_face"
    session.close()

def test_assign_new_subcluster(session_factory):
    uow = UnitOfWork(session_factory)
    
    new_vec = np.zeros(512, dtype=np.float32)
    new_vec[5] = 1.0
    
    with uow:
        assign_face_to_subclusters(uow, face_id=4, embedding=new_vec, subclusters_with_exemplars=[])
        uow.commit()
        
    # Unmatched faces create an unidentified staging group; no temporary person.
    session = session_factory()
    subclusters = session.query(Subcluster).all()
    assert len(subclusters) == 1
    assert subclusters[0].member_count == 1
    
    assert session.query(Person).count() == 0
    staging = session.query(StagingItem).all()
    assert len(staging) == 1
    assert staging[0].item_type == "unidentified_group"
    
    logs = session.query(EventLog).filter_by(event_type="unidentified_group_created").all()
    assert len(logs) == 1
    session.close()


def test_assign_duplicate_exemplar_keeps_finite_subcluster_stats(session_factory):
    uow = UnitOfWork(session_factory)
    vec = np.zeros(512, dtype=np.float32)
    vec[0] = 1.0
    with uow:
        person = Person(display_name="Duplicate", status="active")
        uow.session.add(person)
        uow.session.flush()
        sub = Subcluster(
            person_id=person.person_id,
            exemplar_face_ids=json.dumps([1]),
            centroid_vector=vec.tobytes(),
            member_count=1,
            intra_mean=0.0,
            intra_std=0.0,
            status="active",
        )
        uow.session.add(sub)
        uow.session.flush()
        subcluster_id = sub.subcluster_id
        assign_face_to_subclusters(uow, 2, vec, [(sub, [vec])])
        uow.commit()

    with session_factory() as session:
        stored = session.get(Subcluster, subcluster_id)
        assert stored.intra_mean == 0.0
        assert stored.intra_std == 0.0
