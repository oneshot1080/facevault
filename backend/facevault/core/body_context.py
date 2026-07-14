"""Context-only body hints; this service never assigns a body automatically."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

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
            person_ids.update(self._known_person_ids(neighbor.photo_id))

        signal = "same_burst"
        occurrence_counts = {person_id: 1 for person_id in person_ids}
        if not person_ids:
            occurrence_counts = self._same_day_occurrences(photo)
            person_ids = {person_id for person_id, count in occurrence_counts.items() if count >= 2}
            signal = "same_day_cooccurrence"

        created = []
        for person_id in sorted(person_ids):
            payload = {
                "body_id": body_id,
                "photo_id": photo.photo_id,
                "candidate_person_id": person_id,
                "signal": signal,
                "occurrence_count": occurrence_counts.get(person_id, 1),
                "confidence": min(0.9, 0.2 * occurrence_counts.get(person_id, 1)),
            }
            if signal == "same_burst":
                payload["burst_window_sec"] = self.BURST_WINDOW_SEC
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

    def _known_person_ids(self, photo_id: int) -> set[int]:
        person_ids = set()
        faces = self.uow.session.query(Face).filter(Face.photo_id == photo_id).all()
        for face in faces:
            memberships = self.uow.session.query(SubclusterMember).filter_by(face_id=face.face_id).all()
            for membership in memberships:
                subcluster = self.uow.session.get(Subcluster, membership.subcluster_id)
                if subcluster is not None and subcluster.person_id is not None:
                    person_ids.add(subcluster.person_id)
        return person_ids

    def _same_day_occurrences(self, photo: Photo) -> dict[int, int]:
        start = datetime.combine(photo.taken_at.date(), datetime.min.time())
        end = start + timedelta(days=1)
        body_photo_ids = {
            photo_id for (photo_id,) in self.uow.session.query(Body.photo_id).join(
                Photo, Body.photo_id == Photo.photo_id
            ).filter(Photo.taken_at >= start, Photo.taken_at < end,
                     Photo.photo_id != photo.photo_id).all()
        }
        counts: dict[int, int] = {}
        for photo_id in body_photo_ids:
            for person_id in self._known_person_ids(photo_id):
                counts[person_id] = counts.get(person_id, 0) + 1
        return counts
