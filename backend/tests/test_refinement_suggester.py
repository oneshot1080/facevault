# tests/test_refinement_suggester.py
import pytest
import json
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, Subcluster, Person, StagingItem, SubclusterMember
from facevault.core.uow import UnitOfWork
from facevault.core.refinement_suggester import process_refinement_suggestions

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

def test_suggests_person_merge(session_factory):
    uow = UnitOfWork(session_factory)
    
    with uow:
        # Create two people, two subclusters
        p1 = Person(person_id=1, display_name="Person A", status="active")
        p2 = Person(person_id=2, display_name="Person B", status="active")
        
        sub1 = Subcluster(subcluster_id=10, person_id=1, status="active", exemplar_face_ids="[1]")
        sub2 = Subcluster(subcluster_id=20, person_id=2, status="active", exemplar_face_ids="[2]")
        
        m1 = SubclusterMember(subcluster_id=10, face_id=1)
        m2 = SubclusterMember(subcluster_id=20, face_id=2)
        
        uow.session.add_all([p1, p2, sub1, sub2, m1, m2])
        uow.session.commit()
        
    with uow:
        # Simulate HDBSCAN grouped face 1 and face 2 together
        process_refinement_suggestions(uow, proposed_clusters=[{1, 2}])
        uow.commit()
        
    # Verify staging item 'suggested_person_merge' was created
    session = session_factory()
    staging_items = session.query(StagingItem).all()
    assert len(staging_items) == 1
    assert staging_items[0].item_type == "suggested_person_merge"
    payload = json.loads(staging_items[0].payload_json)
    assert payload["person_id_1"] == 1
    assert payload["person_id_2"] == 2
    session.close()


def test_suggests_split_when_one_person_is_partitioned_into_two_clusters(session_factory):
    uow = UnitOfWork(session_factory)

    with uow:
        person = Person(person_id=1, display_name="Person A", status="active")
        subcluster = Subcluster(
            subcluster_id=10,
            person_id=1,
            status="active",
            exemplar_face_ids="[1, 2, 3, 4]",
        )
        uow.session.add_all([person, subcluster])
        uow.session.add_all([
            SubclusterMember(subcluster_id=10, face_id=face_id)
            for face_id in (1, 2, 3, 4)
        ])
        uow.session.commit()

    with uow:
        process_refinement_suggestions(uow, proposed_clusters=[{1, 2}, {3, 4}])
        uow.commit()

    session = session_factory()
    staging_items = session.query(StagingItem).filter_by(item_type="suggested_split").all()
    assert len(staging_items) == 1
    assert json.loads(staging_items[0].payload_json) == {
        "person_id": 1,
        "source_subcluster_id": 10,
        "proposed_clusters": [[1, 2], [3, 4]],
    }
    session.close()
