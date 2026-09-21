from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from facevault.core.uow import UnitOfWork
from facevault.db.models import (
    Face,
    Person,
    PhotoIdentityAssignment,
    StagingItem,
    Subcluster,
    SubclusterMember,
)


class StagingMergeService:
    """Service to approve or dismiss smart merge suggestions."""

    def __init__(self, uow: UnitOfWork) -> None:
        self.uow = uow

    def _assign_subcluster_faces(self, subcluster: Subcluster, target_person_id: int) -> None:
        """Create PhotoIdentityAssignment records for all faces in the merged subcluster."""
        assigned_face_ids: set[int] = set()

        members = (
            self.uow.session.query(SubclusterMember)
            .filter_by(subcluster_id=subcluster.subcluster_id)
            .all()
        )
        for m in members:
            face = self.uow.session.get(Face, m.face_id)
            if face and face.photo_id:
                exists = (
                    self.uow.session.query(PhotoIdentityAssignment)
                    .filter_by(
                        photo_id=face.photo_id,
                        person_id=target_person_id,
                        face_id=face.face_id,
                    )
                    .first()
                )
                if not exists:
                    self.uow.session.add(
                        PhotoIdentityAssignment(
                            photo_id=face.photo_id,
                            person_id=target_person_id,
                            evidence_type="face",
                            face_id=face.face_id,
                            assignment_method="smart_merge_approval",
                            authority="manual",
                        )
                    )
                assigned_face_ids.add(face.face_id)

        if subcluster.exemplar_face_ids:
            try:
                fids = json.loads(subcluster.exemplar_face_ids)
                for fid in fids:
                    if fid not in assigned_face_ids:
                        face = self.uow.session.get(Face, fid)
                        if face and face.photo_id:
                            exists = (
                                self.uow.session.query(PhotoIdentityAssignment)
                                .filter_by(
                                    photo_id=face.photo_id,
                                    person_id=target_person_id,
                                    face_id=face.face_id,
                                )
                                .first()
                            )
                            if not exists:
                                self.uow.session.add(
                                    PhotoIdentityAssignment(
                                       photo_id=face.photo_id,
                                       person_id=target_person_id,
                                       evidence_type="face",
                                       face_id=face.face_id,
                                       assignment_method="smart_merge_approval",
                                       authority="manual",
                                    )
                                )
                            assigned_face_ids.add(face.face_id)
            except Exception:
                pass

        if hasattr(Face, "subcluster_id"):
            faces = (
                self.uow.session.query(Face)
                .filter_by(subcluster_id=subcluster.subcluster_id)
                .all()
            )
            for f in faces:
                if f.face_id not in assigned_face_ids and f.photo_id:
                    exists = (
                        self.uow.session.query(PhotoIdentityAssignment)
                        .filter_by(
                            photo_id=f.photo_id,
                            person_id=target_person_id,
                            face_id=f.face_id,
                        )
                        .first()
                    )
                    if not exists:
                        self.uow.session.add(
                            PhotoIdentityAssignment(
                                photo_id=f.photo_id,
                                person_id=target_person_id,
                                evidence_type="face",
                                face_id=f.face_id,
                                assignment_method="smart_merge_approval",
                                authority="manual",
                            )
                        )

    def approve_suggestion(self, staging_id: int) -> dict:
        """Approve a merge suggestion and link the subcluster to target person."""
        with self.uow:
            stg = self.uow.session.get(StagingItem, staging_id)
            if not stg or stg.item_type != "merge_suggestion":
                raise ValueError("Merge suggestion staging item not found")

            payload = json.loads(stg.payload_json or "{}")
            target_person_id = payload.get("target_person_id")
            if not target_person_id:
                raise ValueError("Missing target_person_id in suggestion payload")

            person = self.uow.session.get(Person, target_person_id)
            if not person:
                raise ValueError(f"Target person {target_person_id} not found")

            subcluster = self.uow.session.get(Subcluster, stg.subcluster_id)
            if not subcluster:
                raise ValueError(f"Subcluster {stg.subcluster_id} not found")

            subcluster.person_id = target_person_id
            stg.review_state = "approved"
            stg.resolution = "approved"
            stg.resolved_at = datetime.utcnow()

            self._assign_subcluster_faces(subcluster, target_person_id)

            self.uow.event_log.add_log(
                event_type="merge_suggestion_approved",
                actor="user",
                target_type="subcluster",
                target_id=subcluster.subcluster_id,
                trigger_reason={"staging_id": staging_id, "target_person_id": target_person_id},
            )
            self.uow.commit()
            return {
                "success": True,
                "message": f"Subcluster {subcluster.subcluster_id} merged into person {target_person_id}",
            }

    def dismiss_suggestion(self, staging_id: int) -> dict:
        """Dismiss a merge suggestion."""
        with self.uow:
            stg = self.uow.session.get(StagingItem, staging_id)
            if not stg or stg.item_type != "merge_suggestion":
                raise ValueError("Merge suggestion staging item not found")

            stg.review_state = "dismissed"
            stg.resolution = "dismissed"
            stg.resolved_at = datetime.utcnow()

            self.uow.event_log.add_log(
                event_type="merge_suggestion_dismissed",
                actor="user",
                target_type="staging_item",
                target_id=staging_id,
                trigger_reason={"subcluster_id": stg.subcluster_id},
            )
            self.uow.commit()
            return {"success": True, "message": f"Suggestion {staging_id} dismissed"}

    def approve_all(self) -> dict:
        """Atomically approve all pending merge suggestions."""
        approved_count = 0
        with self.uow:
            pending_items = (
                self.uow.session.query(StagingItem)
                .filter_by(item_type="merge_suggestion", review_state="pending")
                .all()
            )

            for stg in pending_items:
                payload = json.loads(stg.payload_json or "{}")
                target_person_id = payload.get("target_person_id")
                if target_person_id and stg.subcluster_id:
                    sub = self.uow.session.get(Subcluster, stg.subcluster_id)
                    person = self.uow.session.get(Person, target_person_id)
                    if sub and person:
                        sub.person_id = target_person_id
                        stg.review_state = "approved"
                        stg.resolution = "approved"
                        stg.resolved_at = datetime.utcnow()
                        self._assign_subcluster_faces(sub, target_person_id)
                        approved_count += 1

            self.uow.event_log.add_log(
                event_type="merge_suggestions_batch_approved",
                actor="user",
                target_type="staging_item",
                target_id=0,
                trigger_reason={"approved_count": approved_count},
            )
            self.uow.commit()

        return {"success": True, "approved_count": approved_count}
