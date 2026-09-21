from __future__ import annotations

import json
from typing import Optional
import numpy as np

import facevault.core.event_types as event_types
from facevault.core.uow import UnitOfWork
from facevault.db.models import (
    Embedding,
    Face,
    Person,
    PhotoIdentityAssignment,
    StagingItem,
    Subcluster,
    SubclusterMember,
)

# Ensure event types used by retroactive matcher are recognized in event_log validation
if "retroactive_scan_completed" not in event_types.EVENT_TYPES:
    event_types.EVENT_TYPES = event_types.EVENT_TYPES | {"retroactive_scan_completed"}


class RetroactiveMatcher:
    """Fast vectorized retroactive matching for newly enrolled or updated persons."""

    def __init__(self, uow: UnitOfWork) -> None:
        self.uow = uow

    def match_and_triage(
        self,
        person_id: int,
        tier1_threshold: float = 0.35,
        tier2_threshold: float = 0.45,
    ) -> dict:
        auto_merged: list[int] = []
        suggested: list[int] = []

        with self.uow:
            person = self.uow.session.get(Person, person_id)
            if person is None or not person.primary_subcluster_id:
                return {
                    "auto_merged_subclusters": [],
                    "suggested_subclusters": [],
                    "total_scanned": 0,
                }

            primary_sub = self.uow.session.get(Subcluster, person.primary_subcluster_id)
            if primary_sub is None or not primary_sub.centroid_vector:
                return {
                    "auto_merged_subclusters": [],
                    "suggested_subclusters": [],
                    "total_scanned": 0,
                }

            # 1. Collect Person Vectors (Centroid + Exemplars)
            person_vectors: list[np.ndarray] = []
            c_vec = np.frombuffer(primary_sub.centroid_vector, dtype=np.float32)
            c_norm = np.linalg.norm(c_vec)
            if c_norm > 0:
                person_vectors.append(c_vec / c_norm)

            if primary_sub.exemplar_face_ids:
                try:
                    fids = json.loads(primary_sub.exemplar_face_ids)
                    for fid in fids:
                        face = self.uow.session.get(Face, fid)
                        if face and face.embedding_id:
                            emb = self.uow.session.get(Embedding, face.embedding_id)
                            if emb and emb.vector:
                                e_vec = np.frombuffer(emb.vector, dtype=np.float32)
                                e_norm = np.linalg.norm(e_vec)
                                if e_norm > 0:
                                    person_vectors.append(e_vec / e_norm)
                except Exception:
                    pass

            if not person_vectors:
                return {
                    "auto_merged_subclusters": [],
                    "suggested_subclusters": [],
                    "total_scanned": 0,
                }

            # E_P shape: (M, 512)
            E_P = np.stack(person_vectors, axis=0)

            # 2. Collect Candidate Unassigned Subclusters
            candidates = (
                self.uow.session.query(Subcluster)
                .filter(Subcluster.person_id.is_(None), Subcluster.status == "active")
                .all()
            )

            candidate_subs: list[Subcluster] = []
            candidate_vectors: list[np.ndarray] = []

            for sub in candidates:
                if sub.centroid_vector:
                    s_vec = np.frombuffer(sub.centroid_vector, dtype=np.float32)
                    s_norm = np.linalg.norm(s_vec)
                    if s_norm > 0:
                        candidate_subs.append(sub)
                        candidate_vectors.append(s_vec / s_norm)

            if not candidate_vectors:
                return {
                    "auto_merged_subclusters": [],
                    "suggested_subclusters": [],
                    "total_scanned": 0,
                }

            # E_C shape: (N, 512)
            E_C = np.stack(candidate_vectors, axis=0)

            # Cosine similarity matrix: (M, N) via matrix multiplication
            sim_matrix = np.dot(E_P, E_C.T)
            max_sim_per_candidate = np.max(sim_matrix, axis=0)
            min_dist_per_candidate = 1.0 - np.clip(max_sim_per_candidate, -1.0, 1.0)

            for sub, dist in zip(candidate_subs, min_dist_per_candidate):
                dist = float(dist)
                if dist <= tier1_threshold:
                    # Tier 1: Auto-Merge
                    sub.person_id = person.person_id
                    auto_merged.append(sub.subcluster_id)

                    # Update PhotoIdentityAssignment for faces in this subcluster
                    assigned_face_ids: set[int] = set()
                    members = (
                        self.uow.session.query(SubclusterMember)
                        .filter_by(subcluster_id=sub.subcluster_id)
                        .all()
                    )
                    for m in members:
                        face = self.uow.session.get(Face, m.face_id)
                        if face and face.photo_id:
                            existing_assign = (
                                self.uow.session.query(PhotoIdentityAssignment)
                                .filter_by(
                                    photo_id=face.photo_id,
                                    person_id=person.person_id,
                                    face_id=face.face_id,
                                )
                                .first()
                            )
                            if not existing_assign:
                                self.uow.session.add(
                                    PhotoIdentityAssignment(
                                        photo_id=face.photo_id,
                                        person_id=person.person_id,
                                        evidence_type="face",
                                        face_id=face.face_id,
                                        assignment_method="retroactive_auto_merge",
                                        authority="auto",
                                    )
                                )
                            assigned_face_ids.add(face.face_id)

                    if hasattr(Face, "subcluster_id"):
                        faces = (
                            self.uow.session.query(Face)
                            .filter_by(subcluster_id=sub.subcluster_id)
                            .all()
                        )
                        for f in faces:
                            if f.face_id not in assigned_face_ids and f.photo_id:
                                existing_assign = (
                                    self.uow.session.query(PhotoIdentityAssignment)
                                    .filter_by(
                                        photo_id=f.photo_id,
                                        person_id=person.person_id,
                                        face_id=f.face_id,
                                    )
                                    .first()
                                )
                                if not existing_assign:
                                    self.uow.session.add(
                                        PhotoIdentityAssignment(
                                            photo_id=f.photo_id,
                                            person_id=person.person_id,
                                            evidence_type="face",
                                            face_id=f.face_id,
                                            assignment_method="retroactive_auto_merge",
                                            authority="auto",
                                        )
                                    )

                elif dist <= tier2_threshold:
                    # Tier 2: Suggestion
                    existing_stg = (
                        self.uow.session.query(StagingItem)
                        .filter_by(
                            subcluster_id=sub.subcluster_id,
                            item_type="merge_suggestion",
                            review_state="pending",
                        )
                        .first()
                    )
                    payload = {
                        "target_person_id": person.person_id,
                        "target_person_name": person.display_name,
                        "distance": round(dist, 4),
                        "similarity_percentage": round((1.0 - dist) * 100, 1),
                        "member_count": sub.member_count or 0,
                        "reason": "tiered_retroactive_match",
                    }
                    rep_face_id: Optional[int] = None
                    if sub.exemplar_face_ids:
                        try:
                            fids = json.loads(sub.exemplar_face_ids)
                            if fids:
                                rep_face_id = fids[0]
                        except Exception:
                            pass

                    if rep_face_id is None:
                        first_member = (
                            self.uow.session.query(SubclusterMember)
                            .filter_by(subcluster_id=sub.subcluster_id)
                            .first()
                        )
                        if first_member:
                            rep_face_id = first_member.face_id

                    if existing_stg:
                        existing_stg.payload_json = json.dumps(payload)
                        if rep_face_id is not None and existing_stg.representative_face_id is None:
                            existing_stg.representative_face_id = rep_face_id
                    else:
                        stg = StagingItem(
                            item_type="merge_suggestion",
                            payload_json=json.dumps(payload),
                            subcluster_id=sub.subcluster_id,
                            representative_face_id=rep_face_id,
                            review_state="pending",
                        )
                        self.uow.session.add(stg)
                    suggested.append(sub.subcluster_id)

            self.uow.event_log.add_log(
                event_type="retroactive_scan_completed",
                actor="system",
                target_type="person",
                target_id=person.person_id,
                trigger_reason={
                    "tier1_threshold": tier1_threshold,
                    "tier2_threshold": tier2_threshold,
                },
                after_state={
                    "auto_merged_count": len(auto_merged),
                    "auto_merged_ids": auto_merged,
                    "suggested_count": len(suggested),
                    "suggested_ids": suggested,
                },
            )
            self.uow.commit()

        return {
            "auto_merged_subclusters": auto_merged,
            "suggested_subclusters": suggested,
            "total_scanned": len(candidate_subs),
        }
