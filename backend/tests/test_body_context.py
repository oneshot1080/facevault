import json
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.body_context import BodyContextService
from facevault.core.uow import UnitOfWork
from facevault.db.models import Base, Body, EventLog, Face, Person, Photo, Subcluster, SubclusterMember


def test_body_context_creates_staging_hint_for_same_burst(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'body.sqlite'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    uow = UnitOfWork(Session)
    taken_at = datetime(2026, 1, 1, 10, 0, 0)
    with uow:
        person = Person(display_name="Known", status="active")
        body_photo = Photo(file_path="body.jpg", file_hash="body", imported_at=taken_at, taken_at=taken_at, status="active")
        face_photo = Photo(file_path="face.jpg", file_hash="face", imported_at=taken_at, taken_at=taken_at + timedelta(seconds=2), status="active")
        uow.session.add_all([person, body_photo, face_photo])
        uow.session.flush()
        body = Body(photo_id=body_photo.photo_id, bbox_x=0, bbox_y=0, bbox_w=10, bbox_h=10, detection_confidence=.9)
        face = Face(photo_id=face_photo.photo_id, detection_confidence=.9)
        uow.session.add_all([body, face])
        uow.session.flush()
        sub = Subcluster(person_id=person.person_id, status="active", exemplar_face_ids="[]", member_count=1)
        uow.session.add(sub)
        uow.session.flush()
        uow.session.add(SubclusterMember(subcluster_id=sub.subcluster_id, face_id=face.face_id))
        hints = BodyContextService(uow).create_hints(body.body_id)
        payload_json = hints[0].payload_json
        person_id = person.person_id
        uow.commit()

    assert len(hints) == 1
    payload = json.loads(payload_json)
    assert payload["candidate_person_id"] == person_id
    assert payload["signal"] == "same_burst"
    with Session() as session:
        assert session.query(EventLog).filter_by(event_type="body_hint_created").count() == 1
    engine.dispose()


def test_body_context_creates_same_day_hint_with_occurrence_count(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'body-day.sqlite'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    taken_at = datetime(2026, 1, 1, 10, 0, 0)
    with UnitOfWork(Session) as uow:
        person = Person(display_name="Known", status="active")
        body_photo = Photo(file_path="body.jpg", file_hash="body-day", imported_at=taken_at,
                           taken_at=taken_at, status="active")
        known_photos = [
            Photo(file_path=f"known-{idx}.jpg", file_hash=f"known-day-{idx}",
                  imported_at=taken_at, taken_at=taken_at + timedelta(hours=idx + 1), status="active")
            for idx in range(2)
        ]
        uow.session.add_all([person, body_photo, *known_photos])
        uow.session.flush()
        body = Body(photo_id=body_photo.photo_id, bbox_x=0, bbox_y=0, bbox_w=10, bbox_h=10,
                    detection_confidence=.9)
        uow.session.add(body)
        uow.session.flush()
        sub = Subcluster(person_id=person.person_id, status="active", exemplar_face_ids="[]", member_count=2)
        uow.session.add(sub)
        uow.session.flush()
        for photo in known_photos:
            uow.session.add(Body(photo_id=photo.photo_id, bbox_x=0, bbox_y=0, bbox_w=10, bbox_h=10,
                                 detection_confidence=.9))
            face = Face(photo_id=photo.photo_id, detection_confidence=.9)
            uow.session.add(face)
            uow.session.flush()
            uow.session.add(SubclusterMember(subcluster_id=sub.subcluster_id, face_id=face.face_id))

        hints = BodyContextService(uow).create_hints(body.body_id)
        payload = json.loads(hints[0].payload_json)
        uow.commit()

    assert len(hints) == 1
    assert payload["signal"] == "same_day_cooccurrence"
    assert payload["occurrence_count"] == 2
    assert payload["confidence"] == 0.4
    engine.dispose()
