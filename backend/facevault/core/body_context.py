"""Context-only body hints; this service never assigns a body automatically."""

from __future__ import annotations

import json
from datetime import timedelta

from facevault.db.models import Body, Face, Photo, StagingItem, Subcluster, SubclusterMember


class BodyContextService:
    BURST_WINDOW_SEC = 5

    def __init__(self, uow):
        self.uow = uow

    def create_hints(self, body_id: int) -> list[StagingItem]:
        body = self.uow.session.get(Body, body_id)
        if body is None:
            raise ValueError(f"Body not found: {body_id}")
        photo = self.uow.session.get(Photo, body.photo_id)
        if photo is None or photo.taken_at is None:
            return []

        start = photo.taken_at - timedelta(seconds=self.BURST_WINDOW_SEC)
        end = photo.taken_at + timedelta(seconds=self.BURST_WINDOW_SEC)
        neighboring_photos = (
            self.uow.session.query(Photo)
            .filter(Photo.photo_id != photo.photo_id, Photo.taken_at >= start, Photo.taken_at <= end)
            .all()
        )
        person_ids = set()
        for neighbor in neighboring_photos:
            faces = self.uow.session.query(Face).filter(Face.photo_id == neighbor.photo_id).all()
            for face in faces:
                memberships = self.uow.session.query(SubclusterMember).filter_by(face_id=face.face_id).all()
                for membership in memberships:
                    subcluster = self.uow.session.get(Subcluster, membership.subcluster_id)
                    if subcluster is not None and subcluster.person_id is not None:
                        person_ids.add(subcluster.person_id)

        created = []
        for person_id in sorted(person_ids):
            payload = {
                "body_id": body_id,
                "photo_id": photo.photo_id,
                "candidate_person_id": person_id,
                "signal": "same_burst",
                "burst_window_sec": self.BURST_WINDOW_SEC,
            }
            item = StagingItem(item_type="body_hint", payload_json=json.dumps(payload))
            self.uow.session.add(item)
            self.uow.session.flush()
            self.uow.event_log.add_log(
                event_type="body_hint_created",
                actor="system",
                target_type="photo",
                target_id=photo.photo_id,
                trigger_reason=payload,
                after_state=payload,
            )
            created.append(item)
        return created
