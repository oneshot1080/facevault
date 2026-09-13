import json
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.db.models import (
    Base,
    Embedding,
    EventLog,
    Face,
    Person,
    Photo,
    PhotoIdentityAssignment,
    PhotoLocation,
    StagingItem,
    Subcluster,
    SubclusterMember,
)
from facevault.core.file_hash import sha256_file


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


def _photo(session, path, content=b"image"):
    path.write_bytes(content)
    photo = Photo(file_path=str(path), file_hash=sha256_file(path), status="active")
    session.add(photo)
    session.flush()
    return photo


def test_desired_locations_use_display_names_and_union_all_confirmed_evidence(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    source = tmp_path / "incoming.jpg"
    photo = _photo(session, source)
    nhung = Person(display_name="Nhung", status="active")
    ha = Person(display_name="Ha", status="active")
    lan = Person(display_name="Lan", status="active")
    session.add_all([nhung, ha, lan])
    session.flush()
    _confirmed_face(session, photo, ha)
    session.add(PhotoIdentityAssignment(
        photo_id=photo.photo_id,
        person_id=lan.person_id,
        evidence_type="body_hint",
        assignment_method="manual",
    ))

    locations = StagingAllocationService(session, tmp_path / "library").desired_locations(
        photo.photo_id, (nhung.person_id,)
    )

    assert [(location.role, location.directory.name, location.person_id) for location in locations] == [
        ("canonical", "Nhung", nhung.person_id),
        ("person_copy", "Ha", ha.person_id),
        ("person_copy", "Lan", lan.person_id),
    ]
    assert not (tmp_path / "library" / f"Person_{nhung.person_id}").exists()
    session.close()
    engine.dispose()


def test_desired_locations_distinguish_no_face_from_unknown(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    no_face = _photo(session, tmp_path / "no-face.jpg", b"no face")
    unknown = _photo(session, tmp_path / "unknown.jpg", b"unknown")
    session.add(Face(photo_id=unknown.photo_id))
    session.flush()
    service = StagingAllocationService(session, tmp_path / "library")

    assert service.desired_locations(no_face.photo_id)[0].directory.name == "No_Face"
    assert service.desired_locations(unknown.photo_id)[0].directory.name == "Unknown"
    session.close()
    engine.dispose()


def test_allocate_photo_creates_full_person_copies_rows_and_location_events(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    photo = _photo(session, tmp_path / "incoming.jpg", b"two people")
    photo.import_batch_id = "batch-4"
    nhung = Person(display_name="Nhung", status="active")
    ha = Person(display_name="Ha", status="active")
    session.add_all([nhung, ha])
    session.flush()
    _confirmed_face(session, photo, nhung)
    _confirmed_face(session, photo, ha)

    result = StagingAllocationService(session, tmp_path / "library").allocate_photo(photo.photo_id)

    assert Path(result.primary_destination).read_bytes() == b"two people"
    assert len(result.copied_destinations) == 1
    assert result.copied_destinations[0].read_bytes() == b"two people"
    rows = session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).order_by(PhotoLocation.role).all()
    assert {(Path(row.path).parent.name, row.role, row.person_id) for row in rows} == {
        ("Nhung", "canonical", nhung.person_id),
        ("Ha", "person_copy", ha.person_id),
    }
    events = session.query(EventLog).filter_by(event_type="photo_location_created").all()
    assert len(events) == 2
    for event in events:
        state = json.loads(event.after_state)
        assert set(state) >= {"photo_id", "path", "role", "person_id", "content_hash", "operation_id", "batch_id"}
        assert state["content_hash"] == photo.file_hash
        assert state["batch_id"] == "batch-4"
    session.close()
    engine.dispose()


def test_allocate_photo_reuses_same_hash_destinations_without_suffixes(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    photo = _photo(session, tmp_path / "incoming.jpg", b"retry")
    nhung = Person(display_name="Nhung", status="active")
    ha = Person(display_name="Ha", status="active")
    session.add_all([nhung, ha])
    session.flush()
    _confirmed_face(session, photo, nhung)
    _confirmed_face(session, photo, ha)
    service = StagingAllocationService(session, tmp_path / "library")

    first = service.allocate_photo(photo.photo_id)
    second = service.allocate_photo(photo.photo_id)

    assert second.primary_destination == first.primary_destination
    assert second.copied_destinations == first.copied_destinations
    assert not list((tmp_path / "library").rglob("incoming_1.jpg"))
    assert session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).count() == 2
    session.close()
    engine.dispose()


def test_allocate_photo_never_overwrites_different_hash_destination(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    photo = _photo(session, tmp_path / "incoming.jpg", b"ours")
    person = Person(display_name="Nhung", status="active")
    session.add(person)
    session.flush()
    _confirmed_face(session, photo, person)
    occupied = tmp_path / "library" / "Nhung" / "incoming.jpg"
    occupied.parent.mkdir(parents=True)
    occupied.write_bytes(b"someone else")

    result = StagingAllocationService(session, tmp_path / "library").allocate_photo(photo.photo_id)

    assert occupied.read_bytes() == b"someone else"
    assert result.primary_destination == occupied.with_name("incoming_1.jpg")
    assert result.primary_destination.read_bytes() == b"ours"
    assert session.query(PhotoLocation).filter_by(path=str(result.primary_destination)).one().content_hash == photo.file_hash
    session.close()
    engine.dispose()


def test_allocate_photo_rejects_do_not_scan_before_filesystem_or_database_mutation(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    forbidden = tmp_path / "library" / "DoNot_Scan" / "secret.jpg"
    forbidden.parent.mkdir(parents=True)
    photo = _photo(session, forbidden, b"secret")

    result = StagingAllocationService(session, tmp_path / "library").allocate_photo(photo.photo_id)

    assert result.error == "forbidden_path"
    assert forbidden.read_bytes() == b"secret"
    assert session.query(PhotoLocation).count() == 0
    assert session.query(EventLog).filter(EventLog.event_type.like("photo_location_%")).count() == 0
    session.close()
    engine.dispose()


def test_complete_allocations_removes_obsolete_copy_only_after_commit(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    photo = _photo(session, tmp_path / "incoming.jpg", b"obsolete")
    nhung = Person(display_name="Nhung", status="active")
    ha = Person(display_name="Ha", status="active")
    session.add_all([nhung, ha])
    session.flush()
    _confirmed_face(session, photo, nhung)
    _confirmed_face(session, photo, ha)
    service = StagingAllocationService(session, tmp_path / "library")
    first = service.allocate_photo(photo.photo_id)
    session.commit()
    service.complete_allocations([first])
    obsolete = tmp_path / "library" / "Ha" / "incoming.jpg"

    ha.status = "inactive"
    second = service.allocate_photo(photo.photo_id)

    assert obsolete.is_file()
    assert session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).count() == 1
    session.commit()
    service.complete_allocations([second])
    assert not obsolete.exists()
    session.close()
    engine.dispose()


def test_rollback_allocations_preserves_old_locations_and_database_projection(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    photo = _photo(session, tmp_path / "incoming.jpg", b"rollback projection")
    nhung = Person(display_name="Nhung", status="active")
    ha = Person(display_name="Ha", status="active")
    session.add_all([nhung, ha])
    session.flush()
    _confirmed_face(session, photo, nhung)
    _confirmed_face(session, photo, ha)
    service = StagingAllocationService(session, tmp_path / "library")
    first = service.allocate_photo(photo.photo_id)
    session.commit()
    service.complete_allocations([first])
    original = Path(photo.file_path)
    old_copy = tmp_path / "library" / "Ha" / "incoming.jpg"

    nhung.status = "inactive"
    second = service.allocate_photo(photo.photo_id)
    service.rollback_allocations([second])
    session.rollback()

    assert original.is_file()
    assert old_copy.is_file()
    assert Path(session.get(Photo, photo.photo_id).file_path) == original
    assert session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).count() == 2
    session.close()
    engine.dispose()


def test_committed_journal_reconciliation_finishes_obsolete_cleanup(tmp_path):
    from facevault.core.filesystem_operation import FilesystemOperationJournal

    desired = tmp_path / "library" / "Nhung" / "a.jpg"
    obsolete = tmp_path / "library" / "Ha" / "a.jpg"
    desired.parent.mkdir(parents=True)
    obsolete.parent.mkdir(parents=True)
    desired.write_bytes(b"same")
    obsolete.write_bytes(b"same")
    journal_path = tmp_path / "library" / ".facevault-allocation-journal.json"
    journal = FilesystemOperationJournal(journal_path)
    operation = journal.prepare(
        obsolete,
        desired,
        obsolete_locations=(obsolete,),
        desired_destinations=(desired,),
        content_hash=sha256_file(desired),
    )

    FilesystemOperationJournal.reconcile_file(journal_path, (operation.operation_id,))

    assert desired.is_file()
    assert not obsolete.exists()
    assert not journal_path.exists()


def test_complete_journal_never_deletes_last_or_different_hash_copy(tmp_path):
    from facevault.core.filesystem_operation import FilesystemOperationJournal

    journal_path = tmp_path / "library" / ".facevault-allocation-journal.json"
    last = tmp_path / "library" / "Ha" / "last.jpg"
    missing = tmp_path / "library" / "Nhung" / "last.jpg"
    last.parent.mkdir(parents=True)
    last.write_bytes(b"ours")
    journal = FilesystemOperationJournal(journal_path)
    operation = journal.prepare(
        last,
        missing,
        obsolete_locations=(last,),
        desired_destinations=(missing,),
        content_hash=sha256_file(last),
    )

    journal.complete((operation.operation_id,))

    assert last.is_file()
    assert journal_path.is_file()

    missing.parent.mkdir(parents=True)
    missing.write_bytes(b"ours")
    last.write_bytes(b"someone else")
    journal.complete((operation.operation_id,))
    assert last.read_bytes() == b"someone else"
    assert not journal_path.exists()


def test_allocate_photo_moves_to_confirmed_person_while_pending_group_stays_open(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"image")
    nhung = Person(display_name="Nhung", status="active")
    photo = Photo(file_path=str(source), file_hash=sha256_file(source), status="active")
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
    photo = Photo(file_path=str(source), file_hash=sha256_file(source), status="active")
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
    photo = Photo(file_path=str(source), file_hash=sha256_file(source), status="active")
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
    photo = Photo(file_path=str(source), file_hash=sha256_file(source), status="active")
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
    photo = Photo(file_path=str(source), file_hash=sha256_file(source), status="active")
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
    photo = Photo(file_path=str(source), file_hash=sha256_file(source), status="active")
    session.add_all([nhung, ha, photo]); session.flush(); _confirmed_face(session, photo, nhung); _confirmed_face(session, photo, ha); session.commit()
    planner = StagingAllocationService(session, tmp_path / "organized")
    monkeypatch.setattr(planner.organizer, "_copy_file", lambda *_args: None)
    result = planner.allocate_photo(photo.photo_id, (ha.person_id,))
    assert result.operation_id is not None
    planner.rollback_allocations([result])
    assert source.is_file()
    session.close(); engine.dispose()


def test_late_copy_failure_journal_removes_copy_created_before_failure(tmp_path, monkeypatch):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    source = tmp_path / "late-copy-fail.jpg"
    source.write_bytes(b"image")
    people = [Person(display_name=name, status="active") for name in ("Nhung", "Ha", "Lan")]
    photo = Photo(file_path=str(source), file_hash=sha256_file(source), status="active")
    session.add_all([*people, photo])
    session.flush()
    for person in people:
        _confirmed_face(session, photo, person)
    session.commit()
    planner = StagingAllocationService(session, tmp_path / "organized")
    original_copy = planner.organizer._copy_file
    calls = 0

    def fail_after_write(copy_source, destination_dir, exact_destination=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            return original_copy(copy_source, destination_dir, exact_destination)
        destination_dir.mkdir(parents=True, exist_ok=True)
        (exact_destination or destination_dir / copy_source.name).write_bytes(copy_source.read_bytes())
        return None

    monkeypatch.setattr(planner.organizer, "_copy_file", fail_after_write)

    result = planner.allocate_photo(photo.photo_id)
    planner.rollback_allocations([result])

    assert source.is_file()
    assert not list((tmp_path / "organized").rglob("*.jpg"))
    session.close()
    engine.dispose()


def test_reconcile_keeps_forbidden_persisted_operations_unresolved(tmp_path):
    from facevault.core.filesystem_operation import FilesystemOperationJournal

    for field in ("source", "primary", "copy", "obsolete", "desired"):
        library = tmp_path / field / "library"
        source = tmp_path / field / "source.jpg"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b"source")
        protected = library / "DoNot_Scan" / "copy.jpg"
        protected.parent.mkdir(parents=True)
        protected.write_bytes(b"protected")
        values = {
            "source": protected if field == "source" else source,
            "primary": protected if field == "primary" else library / "Alice" / "source.jpg",
            "copy": (protected,) if field == "copy" else (),
            "obsolete": (protected,) if field == "obsolete" else (),
            "desired": (protected,) if field == "desired" else (),
        }
        journal_path = library / ".facevault-allocation-journal.json"
        journal = FilesystemOperationJournal(journal_path)
        journal.record(
            values["source"], values["primary"], values["copy"],
            obsolete_locations=values["obsolete"], desired_destinations=values["desired"],
            content_hash=sha256_file(protected),
        )
        original_intent = journal_path.read_text(encoding="utf-8")

        FilesystemOperationJournal.reconcile_file(journal_path)

        assert protected.read_bytes() == b"protected", field
        assert journal_path.read_text(encoding="utf-8") == original_intent, field


def test_failed_allocation_reconcile_removes_actual_collision_copy_only(tmp_path, monkeypatch):
    from facevault.core.filesystem_operation import FilesystemOperationJournal
    from facevault.core.staging_allocation_service import DesiredLocation
    from facevault.engine.organizer import FileOrganizer

    factory, engine = _session_factory()
    session = factory()
    source = tmp_path / "incoming.jpg"
    photo = _photo(session, source, b"ours")
    output = tmp_path / "library"
    journal_path = output / ".journal.json"

    class CollisionAfterPrepareJournal(FilesystemOperationJournal):
        def prepare(self, source, primary_destination, copied_destinations=(), **kwargs):
            operation = super().prepare(source, primary_destination, copied_destinations, **kwargs)
            collision = Path(tuple(kwargs["desired_destinations"])[1])
            collision.parent.mkdir(parents=True, exist_ok=True)
            collision.write_bytes(b"someone else")
            return operation

    journal = CollisionAfterPrepareJournal(journal_path)
    organizer = FileOrganizer(output)
    original_copy = organizer._copy_file
    calls = 0

    def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            persisted = json.loads(journal_path.read_text(encoding="utf-8"))[0]
            assert persisted["copied_destinations"] == [str(output / "Bob" / "incoming_1.jpg")]
        return original_copy(*args, **kwargs) if calls == 1 else None

    monkeypatch.setattr(organizer, "_copy_file", fail_second)
    result = organizer.organize_scanned_photo(
        session,
        photo,
        journal=journal,
        desired_locations=(
            DesiredLocation("canonical", output / "Alice", 1),
            DesiredLocation("person_copy", output / "Bob", 2),
            DesiredLocation("person_copy", output / "Carol", 3),
        ),
    )
    collision = output / "Bob" / "incoming.jpg"
    actual_copy = output / "Bob" / "incoming_1.jpg"
    assert actual_copy.read_bytes() == b"ours"

    FilesystemOperationJournal.reconcile_file(journal_path)

    assert collision.read_bytes() == b"someone else"
    assert not actual_copy.exists()
    assert source.read_bytes() == b"ours"
    session.close()
    engine.dispose()


def test_reconcile_interruption_does_not_lose_pending_intent(tmp_path, monkeypatch):
    from facevault.core.filesystem_operation import FilesystemOperationJournal

    library = tmp_path / "library"
    journal_path = library / ".journal.json"
    journal = FilesystemOperationJournal(journal_path)
    desired = library / "Alice" / "committed.jpg"
    obsolete = library / "Bob" / "committed.jpg"
    desired.parent.mkdir(parents=True)
    obsolete.parent.mkdir(parents=True)
    desired.write_bytes(b"committed")
    obsolete.write_bytes(b"committed")
    committed = journal.prepare(
        obsolete,
        desired,
        obsolete_locations=(obsolete,),
        desired_destinations=(desired,),
        content_hash=sha256_file(desired),
    )
    pending_source = tmp_path / "pending.jpg"
    pending_destination = library / "Alice" / "pending.jpg"
    pending_destination.write_bytes(b"pending")
    pending = journal.prepare(
        pending_source,
        pending_destination,
        content_hash=sha256_file(pending_destination),
    )

    def interrupt(_self, *args, **kwargs):
        raise OSError("injected interruption")

    monkeypatch.setattr(FilesystemOperationJournal, "rollback", interrupt)
    FilesystemOperationJournal.reconcile_file(journal_path, (committed.operation_id,))

    persisted_ids = {entry["operation_id"] for entry in json.loads(journal_path.read_text(encoding="utf-8"))}
    assert pending.operation_id in persisted_ids
    assert pending_destination.is_file()


def test_complete_requires_every_desired_copy_before_obsolete_cleanup(tmp_path):
    from facevault.core.filesystem_operation import FilesystemOperationJournal

    library = tmp_path / "library"
    journal_path = library / ".journal.json"
    canonical = library / "Alice" / "incoming.jpg"
    missing_copy = library / "Bob" / "incoming.jpg"
    obsolete = library / "Carol" / "incoming.jpg"
    canonical.parent.mkdir(parents=True)
    obsolete.parent.mkdir(parents=True)
    canonical.write_bytes(b"ours")
    obsolete.write_bytes(b"ours")
    journal = FilesystemOperationJournal(journal_path)
    operation = journal.prepare(
        obsolete,
        canonical,
        obsolete_locations=(obsolete,),
        desired_destinations=(canonical, missing_copy),
        content_hash=sha256_file(canonical),
    )

    journal.complete((operation.operation_id,))

    assert obsolete.is_file()
    assert journal_path.is_file()

    missing_copy.parent.mkdir(parents=True)
    missing_copy.write_bytes(b"ours")
    journal.complete((operation.operation_id,))
    assert not obsolete.exists()
    assert not journal_path.exists()


def test_location_role_change_emits_truthful_removed_and_created_payloads(tmp_path):
    from facevault.core.staging_allocation_service import StagingAllocationService

    factory, engine = _session_factory()
    session = factory()
    photo = _photo(session, tmp_path / "incoming.jpg", b"role change")
    alice = Person(display_name="Alice", status="active")
    bob = Person(display_name="Bob", status="active")
    session.add_all([alice, bob])
    session.flush()
    _confirmed_face(session, photo, alice)
    _confirmed_face(session, photo, bob)
    service = StagingAllocationService(session, tmp_path / "library")
    first = service.allocate_photo(photo.photo_id)
    session.commit()
    service.complete_allocations((first,))
    bob_row = session.query(PhotoLocation).filter_by(photo_id=photo.photo_id, person_id=bob.person_id).one()
    bob_path = bob_row.path
    bob_row.content_hash = "legacy-row-hash"
    session.commit()
    alice.status = "inactive"

    second = service.allocate_photo(photo.photo_id)

    events = session.query(EventLog).filter(
        EventLog.event_type.in_(("photo_location_removed", "photo_location_created"))
    ).order_by(EventLog.event_id).all()
    removed = [json.loads(event.before_state) for event in events if event.before_state]
    created = [json.loads(event.after_state) for event in events if event.after_state]
    assert {
        (state["path"], state["role"], state["person_id"], state["content_hash"], state["operation_id"])
        for state in removed
    } >= {(bob_path, "person_copy", bob.person_id, "legacy-row-hash", second.operation_id)}
    assert {
        (state["path"], state["role"], state["person_id"], state["content_hash"], state["operation_id"])
        for state in created
    } >= {(bob_path, "canonical", bob.person_id, photo.file_hash, second.operation_id)}
    session.close()
    engine.dispose()


def test_rename_person_directory_rollback_on_commit_failure(tmp_path):
    from unittest.mock import patch
    from facevault.core.library_paths import rename_person_directory

    factory, engine = _session_factory()
    session = factory()
    nhung = Person(display_name="Nhung", status="active")
    session.add(nhung)
    session.commit()

    nhung_dir = tmp_path / "Nhung"
    nhung_dir.mkdir(parents=True, exist_ok=True)
    (nhung_dir / "sample.jpg").write_bytes(b"test")

    with patch.object(session, "commit", side_effect=RuntimeError("simulated commit failure")):
        import pytest
        with pytest.raises(RuntimeError, match="simulated commit failure"):
            rename_person_directory(session, nhung, "Cẩm Nhung", tmp_path)

    assert nhung_dir.is_dir()
    assert (nhung_dir / "sample.jpg").is_file()
    assert not (tmp_path / "Cẩm Nhung").exists()
    session.close()
    engine.dispose()


def test_filesystem_operation_journal_reconcile_incomplete_directory_rename(tmp_path):
    from facevault.core.filesystem_operation import FilesystemOperation, FilesystemOperationJournal

    old_dir = tmp_path / "OldName"
    new_dir = tmp_path / "NewName"
    old_dir.mkdir(parents=True, exist_ok=True)
    (old_dir / "file.txt").write_text("content")

    # Simulate that directory was renamed on disk before the crash
    old_dir.rename(new_dir)
    assert not old_dir.exists()
    assert new_dir.exists()

    journal_path = tmp_path / ".fs_journal.json"
    journal = FilesystemOperationJournal(journal_path)
    journal.operations.append(FilesystemOperation(
        source=old_dir,
        primary_destination=new_dir,
        operation_type="directory_rename",
    ))
    journal._persist()
    assert journal_path.is_file()

    # Reconcile uncommitted operations
    FilesystemOperationJournal.reconcile_file(journal_path)

    assert old_dir.is_dir()
    assert (old_dir / "file.txt").is_file()
    assert not new_dir.exists()
    assert not journal_path.is_file()

