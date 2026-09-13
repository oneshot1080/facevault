import json

import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.rescan_service import rebuild_subclusters, remove_existing_photo, remap_staging_references
from facevault.db.models import (
    Base,
    Embedding,
    Face,
    Person,
    Photo,
    PhotoIdentityAssignment,
    PhotoLocation,
    StagingItem,
    Subcluster,
    SubclusterMember,
)


def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def test_remove_existing_photo_deletes_only_target_graph():
    engine, factory = session_factory()
    session = factory()
    person = Person(display_name="Keep", status="active")
    session.add(person)
    session.flush()
    sub = Subcluster(person_id=person.person_id, status="active", exemplar_face_ids="[]")
    session.add(sub)
    session.flush()
    old = Photo(file_path="old.jpg", file_hash="old")
    keep = Photo(file_path="keep.jpg", file_hash="keep")
    e1 = Embedding(vector=np.array([1, 0], dtype=np.float32).tobytes(), dim=2)
    e2 = Embedding(vector=np.array([0, 1], dtype=np.float32).tobytes(), dim=2)
    session.add_all([old, keep, e1, e2])
    session.flush()
    f1, f2 = Face(photo_id=old.photo_id, embedding_id=e1.embedding_id), Face(photo_id=keep.photo_id, embedding_id=e2.embedding_id)
    session.add_all([f1, f2])
    session.flush()
    old_face_id, keep_face_id = f1.face_id, f2.face_id
    session.add_all([
        SubclusterMember(subcluster_id=sub.subcluster_id, face_id=f1.face_id),
        SubclusterMember(subcluster_id=sub.subcluster_id, face_id=f2.face_id),
        StagingItem(item_type="uncertain_face", payload_json=json.dumps({"face_id": f1.face_id})),
    ])
    session.commit()

    result = remove_existing_photo(session, "old.jpg", "old")
    session.commit()
    assert result.photo_id == old.photo_id
    assert session.query(Photo).filter_by(file_path="old.jpg").count() == 1
    assert session.query(Photo).filter_by(file_path="keep.jpg").count() == 1
    assert session.query(Face).filter_by(face_id=old_face_id).count() == 0
    assert session.query(Face).filter_by(face_id=keep_face_id).count() == 1
    assert session.query(Person).filter_by(person_id=person.person_id).count() == 1
    preserved = session.query(StagingItem).one()
    assert "scan_result_changed" in json.loads(preserved.tags_json)
    assert preserved.representative_face_id is None
    session.close()
    engine.dispose()


def test_remove_existing_photo_preserves_typed_unresolved_link_without_payload_ids():
    engine, factory = session_factory()
    session = factory()
    photo = Photo(file_path="typed.jpg", file_hash="typed")
    embedding = Embedding(vector=np.array([1, 0], dtype=np.float32).tobytes(), dim=2)
    session.add_all([photo, embedding])
    session.flush()
    face = Face(photo_id=photo.photo_id, embedding_id=embedding.embedding_id)
    subcluster = Subcluster(status="unidentified", exemplar_face_ids="[]")
    session.add_all([face, subcluster])
    session.flush()
    session.add(SubclusterMember(subcluster_id=subcluster.subcluster_id, face_id=face.face_id))
    item = StagingItem(
        item_type="unidentified_group", payload_json=json.dumps({"note": "typed links only"}),
        photo_id=photo.photo_id, representative_face_id=face.face_id, subcluster_id=subcluster.subcluster_id,
    )
    session.add(item)
    session.commit()

    remove_existing_photo(session, "typed.jpg", "typed")
    session.commit()

    preserved = session.get(StagingItem, item.staging_id)
    assert preserved is not None
    assert "scan_result_changed" in json.loads(preserved.tags_json)
    assert preserved.photo_id is None
    assert preserved.representative_face_id is None
    assert preserved.subcluster_id is None
    session.close()
    engine.dispose()


def test_remap_staging_references_reconnects_replacement_and_preserves_body_hint():
    engine, factory = session_factory()
    session = factory()
    old_photo = Photo(file_path="old.jpg", file_hash="old")
    session.add(old_photo)
    session.flush()
    old_face = Face(photo_id=old_photo.photo_id)
    old_sub = Subcluster(status="unidentified", exemplar_face_ids="[]")
    session.add_all([old_face, old_sub])
    session.flush()
    item = StagingItem(
        item_type="body_hint", photo_id=old_photo.photo_id,
        representative_face_id=old_face.face_id, subcluster_id=old_sub.subcluster_id,
        payload_json=json.dumps({"body_hint": "known"}), tags_json=json.dumps(["body_hint"]),
    )
    session.add(item)
    session.commit()
    removal = remove_existing_photo(session, "old.jpg", "old")
    new_photo = Photo(file_path="new.jpg", file_hash="new")
    new_face = Face(photo_id=None)
    new_sub = Subcluster(status="unidentified", exemplar_face_ids="[]")
    session.add_all([new_photo, new_sub])
    session.flush()
    new_face.photo_id = new_photo.photo_id
    session.add(new_face)
    session.flush()
    session.add(SubclusterMember(subcluster_id=new_sub.subcluster_id, face_id=new_face.face_id))
    session.flush()
    assert remap_staging_references(session, removal, new_photo.photo_id, new_face.face_id, new_sub.subcluster_id) == 1
    session.commit()
    stored = session.get(StagingItem, item.staging_id)
    assert stored.photo_id == new_photo.photo_id
    assert stored.representative_face_id == new_face.face_id
    assert stored.subcluster_id == new_sub.subcluster_id
    assert "body_hint" in json.loads(stored.tags_json)
    assert "replacement_pending" not in json.loads(stored.tags_json)
    session.close(); engine.dispose()


def test_remap_rejects_face_from_other_photo_and_marks_pending():
    engine, factory = session_factory(); session = factory()
    old = Photo(file_path="old.jpg", file_hash="old"); other = Photo(file_path="other.jpg", file_hash="other")
    session.add_all([old, other]); session.flush()
    old_face = Face(photo_id=old.photo_id); wrong_face = Face(photo_id=other.photo_id)
    session.add_all([old_face, wrong_face]); session.flush()
    item = StagingItem(item_type="uncertain_face", photo_id=old.photo_id,
                       representative_face_id=old_face.face_id,
                       payload_json=json.dumps({"face_id": old_face.face_id}))
    session.add(item); session.commit()
    removal = remove_existing_photo(session, "old.jpg", "old")
    replacement = Photo(file_path="replacement.jpg", file_hash="replacement")
    session.add(replacement); session.flush()
    remap_staging_references(session, removal, replacement.photo_id, wrong_face.face_id, None)
    session.commit()
    stored = session.get(StagingItem, item.staging_id)
    assert stored.photo_id is None
    assert "replacement_pending" in json.loads(stored.tags_json)
    session.close(); engine.dispose()


def test_remap_without_replacement_marks_pending():
    engine, factory = session_factory(); session = factory()
    photo = Photo(file_path="old.jpg", file_hash="old"); session.add(photo); session.flush()
    face = Face(photo_id=photo.photo_id); session.add(face); session.flush()
    item = StagingItem(item_type="uncertain_face", photo_id=photo.photo_id,
                       representative_face_id=face.face_id,
                       payload_json=json.dumps({"face_id": face.face_id}))
    session.add(item); session.commit()
    removal = remove_existing_photo(session, "old.jpg", "old")
    remap_staging_references(session, removal)
    assert "replacement_pending" in json.loads(session.get(StagingItem, item.staging_id).tags_json)
    session.close(); engine.dispose()


def test_remove_existing_photo_prefers_path_over_hash_fallback():
    engine, factory = session_factory()
    session = factory()
    path_match = Photo(file_path="target.jpg", file_hash="new-hash")
    hash_match = Photo(file_path="other.jpg", file_hash="old-hash")
    session.add_all([path_match, hash_match])
    session.commit()
    result = remove_existing_photo(session, "target.jpg", "old-hash")
    session.commit()
    assert result.photo_id == path_match.photo_id
    assert session.query(Photo).filter_by(file_path="target.jpg").count() == 1
    assert session.query(Photo).filter_by(file_path="other.jpg").count() == 1
    session.close()
    engine.dispose()


def test_rebuild_subcluster_caps_exemplars_and_marks_empty_inactive():
    engine, factory = session_factory()
    session = factory()
    person = Person(display_name="Threshold", status="active", custom_threshold=0.17)
    session.add(person)
    session.flush()
    sub = Subcluster(person_id=person.person_id, status="active", exemplar_face_ids="[]")
    session.add(sub)
    session.flush()
    person.primary_subcluster_id = sub.subcluster_id
    for index in range(10):
        vector = np.array([1.0, float(index)], dtype=np.float32)
        embedding = Embedding(vector=vector.tobytes(), dim=2)
        session.add(embedding)
        session.flush()
        face = Face(embedding_id=embedding.embedding_id)
        session.add(face)
        session.flush()
        session.add(SubclusterMember(subcluster_id=sub.subcluster_id, face_id=face.face_id))
    session.commit()

    assert rebuild_subclusters(session, {sub.subcluster_id}) == {sub.subcluster_id}
    session.commit()
    refreshed = session.get(Subcluster, sub.subcluster_id)
    assert refreshed.member_count == 10
    assert len(json.loads(refreshed.exemplar_face_ids)) == 8
    assert refreshed.status == "active"
    assert refreshed.intra_mean >= 0
    owner = session.get(Person, person.person_id)
    assert owner.custom_threshold == 0.17
    assert owner.dynamic_threshold == max(0.20, min(0.42, refreshed.intra_mean - 1.5 * refreshed.intra_std))

    session.query(SubclusterMember).delete()
    rebuild_subclusters(session, {sub.subcluster_id})
    session.commit()
    assert refreshed.status == "inactive"
    assert refreshed.member_count == 0
    assert json.loads(refreshed.exemplar_face_ids) == []
    session.close()
    engine.dispose()


def test_invalid_embedding_membership_keeps_cluster_active_and_count():
    engine, factory = session_factory()
    session = factory()
    sub = Subcluster(status="active", exemplar_face_ids="[]")
    session.add(sub)
    session.flush()
    face = Face(embedding_id=None)
    session.add(face)
    session.flush()
    session.add(SubclusterMember(subcluster_id=sub.subcluster_id, face_id=face.face_id))
    session.commit()

    rebuild_subclusters(session, {sub.subcluster_id})
    assert sub.member_count == 1
    assert sub.status == "active"
    assert json.loads(sub.exemplar_face_ids) == []
    session.close()
    engine.dispose()


def test_remove_existing_photo_retains_photo_and_locations_and_converts_manual_membership():
    engine, factory = session_factory()
    session = factory()
    person = Person(display_name="Nhung", status="active")
    session.add(person)
    session.flush()
    sub = Subcluster(person_id=person.person_id, status="active", exemplar_face_ids="[]")
    session.add(sub)
    session.flush()
    photo = Photo(file_path="photo.jpg", file_hash="hash-1")
    session.add(photo)
    session.flush()
    location = PhotoLocation(
        photo_id=photo.photo_id, path="photo.jpg", role="canonical",
        person_id=person.person_id, content_hash="hash-1",
    )
    face = Face(photo_id=photo.photo_id)
    session.add_all([location, face])
    session.flush()
    member = SubclusterMember(
        subcluster_id=sub.subcluster_id, face_id=face.face_id, assignment_method="manual"
    )
    session.add(member)
    session.commit()

    result = remove_existing_photo(session, "photo.jpg", "hash-1")
    session.commit()

    assert result.photo_id == photo.photo_id
    assert session.get(Photo, photo.photo_id) is not None
    assert session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).count() == 1
    assert session.query(Face).filter_by(photo_id=photo.photo_id).count() == 0
    assignment = session.query(PhotoIdentityAssignment).filter_by(
        photo_id=photo.photo_id, person_id=person.person_id
    ).one()
    assert assignment.authority == "manual"
    assert assignment.assignment_method == "user_confirmed"
    session.close()
    engine.dispose()


def test_remove_existing_photo_preserves_existing_manual_assignment_and_removes_inferred():
    engine, factory = session_factory()
    session = factory()
    p1 = Person(display_name="ManualPerson", status="active")
    p2 = Person(display_name="InferredPerson", status="active")
    session.add_all([p1, p2])
    session.flush()
    photo = Photo(file_path="mixed_assign.jpg", file_hash="hash-2")
    session.add(photo)
    session.flush()
    manual_assign = PhotoIdentityAssignment(
        photo_id=photo.photo_id, person_id=p1.person_id, evidence_type="face",
        assignment_method="user_confirmed", authority="manual",
    )
    inferred_assign = PhotoIdentityAssignment(
        photo_id=photo.photo_id, person_id=p2.person_id, evidence_type="face",
        assignment_method="auto_cluster", authority="inferred",
    )
    session.add_all([manual_assign, inferred_assign])
    session.commit()

    remove_existing_photo(session, "mixed_assign.jpg", "hash-2")
    session.commit()

    assert session.query(PhotoIdentityAssignment).filter_by(
        photo_id=photo.photo_id, person_id=p1.person_id
    ).count() == 1
    assert session.query(PhotoIdentityAssignment).filter_by(
        photo_id=photo.photo_id, person_id=p2.person_id
    ).count() == 0
    session.close()
    engine.dispose()

