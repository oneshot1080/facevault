import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.db.models import (
    Base,
    Embedding,
    Face,
    Person,
    Photo,
    StagingItem,
    Subcluster,
    SubclusterMember,
)


def _session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine), engine


def _confirmed_face(session, photo, person):
    embedding = Embedding(vector=b"\x00\x00\x00\x00", dim=1)
    session.add(embedding)
    session.flush()
    face = Face(photo_id=photo.photo_id, embedding_id=embedding.embedding_id)
    session.add(face)
    session.flush()
    subcluster = Subcluster(person_id=person.person_id, member_count=1, status="active")
    session.add(subcluster)
    session.flush()
    session.add(SubclusterMember(subcluster_id=subcluster.subcluster_id, face_id=face.face_id))
    return face, subcluster


def test_allocate_photo_moves_to_confirmed_person_while_pending_group_stays_open(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"image")
    nhung = Person(display_name="Nhung", status="active")
    photo = Photo(file_path=str(source), file_hash="hash-nhung", status="active")
    session.add_all([nhung, photo])
    session.flush()
    _confirmed_face(session, photo, nhung)
    pending_group = Subcluster(person_id=None, member_count=0, status="unidentified")
    session.add(pending_group)
    session.flush()
    pending_face = Face(photo_id=photo.photo_id)
    session.add(pending_face)
    session.flush()
    session.add(SubclusterMember(subcluster_id=pending_group.subcluster_id, face_id=pending_face.face_id))
    pending = StagingItem(
        item_type="unidentified_group",
        payload_json=json.dumps({"subcluster_id": pending_group.subcluster_id}),
        photo_id=photo.photo_id,
        subcluster_id=pending_group.subcluster_id,
    )
    session.add(pending)
    session.commit()

    result = StagingAllocationService(session, tmp_path / "organized").allocate_photo(photo.photo_id)

    assert result.primary_destination == tmp_path / "organized" / "Nhung" / "incoming.jpg"
    assert result.primary_destination.is_file()
    assert pending.resolved_at is None
    assert pending.resolution is None
    session.close()
    engine.dispose()


def test_allocate_group_copies_canonical_photo_when_pending_group_is_resolved(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"image")
    nhung = Person(display_name="Nhung", status="active")
    ha = Person(display_name="Ha", status="active")
    photo = Photo(file_path=str(source), file_hash="hash-copy", status="active")
    session.add_all([nhung, ha, photo])
    session.flush()
    _confirmed_face(session, photo, nhung)
    pending_group = Subcluster(person_id=None, member_count=0, status="unidentified")
    session.add(pending_group)
    session.flush()
    pending_face = Face(photo_id=photo.photo_id)
    session.add(pending_face)
    session.flush()
    session.add(SubclusterMember(subcluster_id=pending_group.subcluster_id, face_id=pending_face.face_id))
    session.commit()

    planner = StagingAllocationService(session, tmp_path / "organized")
    planner.allocate_photo(photo.photo_id)
    pending_group.person_id = ha.person_id
    pending_group.status = "active"
    session.flush()

    results = planner.allocate_group(pending_group.subcluster_id, ha.person_id)

    assert len(results) == 1
    assert (tmp_path / "organized" / "Nhung" / "incoming.jpg").is_file()
    assert (tmp_path / "organized" / "Ha" / "incoming.jpg").is_file()
    assert session.get(Photo, photo.photo_id).file_path == str(tmp_path / "organized" / "Nhung" / "incoming.jpg")
    session.close()
    engine.dispose()


def test_allocate_group_keeps_existing_canonical_path_when_later_person_has_lower_id(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"image")
    ha = Person(display_name="Ha", status="active")
    nhung = Person(display_name="Nhung", status="active")
    photo = Photo(file_path=str(source), file_hash="hash-reverse", status="active")
    session.add_all([ha, nhung, photo])
    session.flush()
    _confirmed_face(session, photo, nhung)
    pending_group = Subcluster(person_id=None, member_count=1, status="unidentified")
    session.add(pending_group)
    session.flush()
    pending_face = Face(photo_id=photo.photo_id)
    session.add(pending_face)
    session.flush()
    session.add(SubclusterMember(subcluster_id=pending_group.subcluster_id, face_id=pending_face.face_id))
    session.commit()

    planner = StagingAllocationService(session, tmp_path / "organized")
    planner.allocate_photo(photo.photo_id)
    canonical = tmp_path / "organized" / "Nhung" / "incoming.jpg"
    pending_group.person_id = ha.person_id
    pending_group.status = "active"
    session.flush()

    planner.allocate_group(pending_group.subcluster_id, ha.person_id)

    assert canonical.is_file()
    assert (tmp_path / "organized" / "Ha" / "incoming.jpg").is_file()
    assert session.get(Photo, photo.photo_id).file_path == str(canonical)
    session.close()
    engine.dispose()


def test_allocate_group_promotes_unknown_canonical_to_confirmed_person(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"image")
    ha = Person(display_name="Ha", status="active")
    photo = Photo(file_path=str(source), file_hash="hash-unknown", status="active")
    session.add_all([ha, photo])
    session.flush()
    pending_group = Subcluster(person_id=None, member_count=1, status="unidentified")
    session.add(pending_group)
    session.flush()
    pending_face = Face(photo_id=photo.photo_id)
    session.add(pending_face)
    session.flush()
    session.add(SubclusterMember(subcluster_id=pending_group.subcluster_id, face_id=pending_face.face_id))
    session.commit()

    planner = StagingAllocationService(session, tmp_path / "organized")
    planner.allocate_photo(photo.photo_id)
    unknown = tmp_path / "organized" / "Unknown" / "incoming.jpg"
    assert unknown.is_file()
    pending_group.person_id = ha.person_id
    pending_group.status = "active"
    session.flush()

    planner.allocate_group(pending_group.subcluster_id, ha.person_id)

    canonical = tmp_path / "organized" / "Ha" / "incoming.jpg"
    assert canonical.is_file()
    assert not unknown.exists()
    assert session.get(Photo, photo.photo_id).file_path == str(canonical)
    session.close()
    engine.dispose()


def test_rollback_allocations_restores_move_and_removes_copies(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"image")
    nhung = Person(display_name="Nhung", status="active")
    ha = Person(display_name="Ha", status="active")
    photo = Photo(file_path=str(source), file_hash="hash-rollback", status="active")
    session.add_all([nhung, ha, photo]); session.flush()
    _confirmed_face(session, photo, nhung)
    session.commit()
    planner = StagingAllocationService(session, tmp_path / "organized")
    result = planner.allocate_photo(photo.photo_id, (ha.person_id,))
    assert result.primary_destination is not None
    assert result.copied_destinations
    planner.rollback_allocations([result])
    assert source.is_file()
    assert not result.primary_destination.exists()
    assert all(not path.exists() for path in result.copied_destinations)
    session.close(); engine.dispose()


def test_durable_journal_reconciles_after_restart(tmp_path):
    from facevault.core.filesystem_operation import FilesystemOperationJournal
    source = tmp_path / "source.jpg"; destination = tmp_path / "managed" / source.name
    destination.parent.mkdir(); destination.write_bytes(b"image")
    journal_path = tmp_path / "managed" / ".facevault-allocation-journal.json"
    journal = FilesystemOperationJournal(journal_path)
    journal.record(source, destination, ())
    assert journal_path.is_file()
    FilesystemOperationJournal.reconcile_file(journal_path)
    assert source.is_file()
    assert not destination.exists()
    assert not journal_path.exists()


def test_journal_updates_collision_destination_and_retains_failed_copy_cleanup(tmp_path, monkeypatch):
    from facevault.core.filesystem_operation import FilesystemOperationJournal
    source = tmp_path / "source.jpg"; destination = tmp_path / "managed" / source.name
    destination.parent.mkdir(); destination.write_bytes(b"existing")
    journal_path = tmp_path / "managed" / ".journal.json"
    journal = FilesystemOperationJournal(journal_path)
    operation = journal.prepare(source, destination)
    actual = tmp_path / "managed" / "source_1.jpg"
    actual.write_bytes(b"new")
    journal.update(operation.operation_id, [actual], actual)
    original_unlink = actual.unlink
    monkeypatch.setattr(type(actual), "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(OSError("locked")))
    journal.rollback()
    assert journal_path.is_file()
    monkeypatch.setattr(type(actual), "unlink", original_unlink)


def test_batch_item_two_failure_rolls_back_item_one(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService
    factory, engine = _session_factory(); session = factory()
    source = tmp_path / "one.jpg"; source.write_bytes(b"one")
    person = Person(display_name="Nhung", status="active")
    first = Photo(file_path=str(source), file_hash="batch-1", status="active")
    second = Photo(file_path=str(tmp_path / "missing.jpg"), file_hash="batch-2", status="active")
    session.add_all([person, first, second]); session.flush(); _confirmed_face(session, first, person); session.commit()
    planner = StagingAllocationService(session, tmp_path / "organized")
    results = [planner.allocate_photo(first.photo_id), planner.allocate_photo(second.photo_id)]
    assert results[1].error == "source_missing"
    planner.rollback_allocations(results)
    assert source.is_file()
    assert not (tmp_path / "organized" / "Nhung" / "one.jpg").exists()
    session.close(); engine.dispose()


def test_copy_failure_rolls_back_canonical_and_keeps_operation_journal(tmp_path, monkeypatch):
    from facevault.core.staging_allocation_service import StagingAllocationService
    factory, engine = _session_factory(); session = factory()
    source = tmp_path / "copy-fail.jpg"; source.write_bytes(b"image")
    nhung, ha = Person(display_name="Nhung", status="active"), Person(display_name="Ha", status="active")
    photo = Photo(file_path=str(source), file_hash="copy-failure", status="active")
    session.add_all([nhung, ha, photo]); session.flush(); _confirmed_face(session, photo, nhung); _confirmed_face(session, photo, ha); session.commit()
    planner = StagingAllocationService(session, tmp_path / "organized")
    monkeypatch.setattr(planner.organizer, "_copy_file", lambda *_args: None)
    result = planner.allocate_photo(photo.photo_id, (ha.person_id,))
    assert result.operation_id is not None
    planner.rollback_allocations([result])
    assert source.is_file()
    session.close(); engine.dispose()
