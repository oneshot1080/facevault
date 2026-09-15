"""Database graph cleanup and statistics rebuild helpers for force rescans."""
from __future__ import annotations

import json
from dataclasses import dataclass
from itertools import combinations

import numpy as np
from sqlalchemy.orm import Session

from facevault.core.exemplars import cosine_distance
from facevault.core.threshold import compute_accept_threshold
from facevault.db.models import (
    Body,
    Embedding,
    Face,
    Person,
    Photo,
    PhotoIdentityAssignment,
    StagingItem,
    Subcluster,
    SubclusterMember,
)


@dataclass(frozen=True)
class RescanRemovalResult:
    photo_id: int
    affected_subcluster_ids: set[int]
    original_path: str
    original_file_hash: str
    affected_face_ids: set[int] = frozenset()
    staging_item_ids: set[int] = frozenset()


def _payload_references(payload: str, face_ids: set[int], subcluster_ids: set[int]) -> bool:
    try:
        value = json.loads(payload)
    except (TypeError, json.JSONDecodeError):
        return False
    values = value if isinstance(value, dict) else {}
    for key in ("face_id", "face_ids", "source_face_id", "target_face_id"):
        candidate = values.get(key)
        if isinstance(candidate, list):
            if any(int(item) in face_ids for item in candidate if str(item).lstrip("-").isdigit()):
                return True
        elif str(candidate).lstrip("-").isdigit() and int(candidate) in face_ids:
            return True
    for key in ("subcluster_id", "candidate_subcluster_id", "subcluster_ids"):
        candidate = values.get(key)
        if isinstance(candidate, list):
            if any(int(item) in subcluster_ids for item in candidate if str(item).lstrip("-").isdigit()):
                return True
        elif str(candidate).lstrip("-").isdigit() and int(candidate) in subcluster_ids:
            return True
    return False


def remove_existing_photo(session: Session, file_path: str, file_hash: str) -> RescanRemovalResult | None:
    """Remove recognition graph rows and inferred assignments for rescan, preserving photo identity and manual authority."""
    # Prefer an exact path match. Only fall back to hash when no path row
    # exists, preventing a stale hash from deleting an unrelated path.
    photo = session.query(Photo).filter_by(file_path=file_path).first()
    if photo is None:
        photo = session.query(Photo).filter_by(file_hash=file_hash).first()
    if photo is None:
        return None
    photo_id, original_path, original_hash = photo.photo_id, photo.file_path, photo.file_hash

    manual_members = (
        session.query(Subcluster.person_id)
        .join(SubclusterMember, SubclusterMember.subcluster_id == Subcluster.subcluster_id)
        .join(Face, Face.face_id == SubclusterMember.face_id)
        .filter(
            Face.photo_id == photo_id,
            SubclusterMember.assignment_method == "manual",
            Subcluster.person_id.is_not(None),
        )
        .distinct()
        .all()
    )
    for (person_id,) in manual_members:
        existing_assignment = (
            session.query(PhotoIdentityAssignment)
            .filter_by(photo_id=photo_id, person_id=person_id)
            .first()
        )
        if existing_assignment is None:
            session.add(
                PhotoIdentityAssignment(
                    photo_id=photo_id,
                    person_id=person_id,
                    evidence_type="face",
                    face_id=None,
                    assignment_method="user_confirmed",
                    authority="manual",
                )
            )
        else:
            existing_assignment.authority = "manual"

    session.query(PhotoIdentityAssignment).filter(
        PhotoIdentityAssignment.photo_id == photo_id,
        (PhotoIdentityAssignment.authority != "manual") | PhotoIdentityAssignment.authority.is_(None),
    ).delete(synchronize_session=False)

    faces = session.query(Face).filter(Face.photo_id == photo_id).all()
    face_ids = {face.face_id for face in faces}
    memberships = session.query(SubclusterMember).filter(SubclusterMember.face_id.in_(face_ids)).all() if face_ids else []
    subcluster_ids = {member.subcluster_id for member in memberships}

    staging_item_ids: set[int] = set()
    for item in session.query(StagingItem).filter(StagingItem.resolved_at.is_(None)).all():
        typed_reference = (
            item.photo_id == photo_id
            or item.representative_face_id in face_ids
            or item.subcluster_id in subcluster_ids
        )
        if typed_reference or _payload_references(item.payload_json, face_ids, subcluster_ids):
            staging_item_ids.add(item.staging_id)
            # A force rescan must not erase a pending user decision. The
            # replacement scan may later remap it; until then keep the case
            # open and make the changed evidence explicit.
            try:
                tags = json.loads(item.tags_json or "[]")
                tags = tags if isinstance(tags, list) else []
            except (TypeError, ValueError, json.JSONDecodeError):
                tags = []
            item.tags_json = json.dumps(sorted(set([*tags, "scan_result_changed"])))
            item.photo_id = None
            item.representative_face_id = None
            item.subcluster_id = None
    if face_ids:
        session.query(PhotoIdentityAssignment).filter(
            PhotoIdentityAssignment.face_id.in_(face_ids)
        ).update({PhotoIdentityAssignment.face_id: None}, synchronize_session=False)
        session.query(StagingItem).filter(
            StagingItem.representative_face_id.in_(face_ids)
        ).update({StagingItem.representative_face_id: None}, synchronize_session=False)
        session.query(Body).filter(
            Body.linked_face_id.in_(face_ids)
        ).update({Body.linked_face_id: None}, synchronize_session=False)
        session.query(SubclusterMember).filter(
            SubclusterMember.face_id.in_(face_ids)
        ).delete(synchronize_session=False)
    session.query(Body).filter(Body.photo_id == photo_id).delete(synchronize_session=False)
    embedding_ids = {face.embedding_id for face in faces if face.embedding_id is not None}
    session.query(Face).filter(Face.photo_id == photo_id).delete(synchronize_session=False)
    session.flush()
    for embedding_id in embedding_ids:
        if session.query(Face).filter(Face.embedding_id == embedding_id).first() is None:
            embedding = session.get(Embedding, embedding_id)
            if embedding is not None:
                session.delete(embedding)
    return RescanRemovalResult(photo_id, subcluster_ids, original_path, original_hash, face_ids, staging_item_ids)


def remap_staging_references(
    session: Session,
    removal: RescanRemovalResult,
    replacement_photo_id: int | None = None,
    replacement_face_id: int | None = None,
    replacement_subcluster_id: int | None = None,
) -> int:
    """Reconnect pending cases to a verified replacement graph.

    Only cases captured by ``remove_existing_photo`` are touched.  Body hints
    and unrelated typed assignments remain intact; a case with no replacement
    stays open and is explicitly marked ``replacement_pending``.
    """
    if replacement_photo_id is not None:
        replacement_photo = session.get(Photo, replacement_photo_id)
        replacement_face = session.get(Face, replacement_face_id) if replacement_face_id is not None else None
        if replacement_photo is None or replacement_face is None or replacement_face.photo_id != replacement_photo_id:
            replacement_photo_id = replacement_face_id = replacement_subcluster_id = None
        elif replacement_subcluster_id is not None:
            membership = session.query(SubclusterMember).filter_by(
                subcluster_id=replacement_subcluster_id, face_id=replacement_face_id
            ).first()
            if membership is None:
                replacement_photo_id = replacement_face_id = replacement_subcluster_id = None
    if not removal.staging_item_ids:
        return 0
    changed = 0
    for item in session.query(StagingItem).filter(StagingItem.staging_id.in_(removal.staging_item_ids)).all():
        if item.resolved_at is not None:
            continue
        tags = []
        try:
            parsed = json.loads(item.tags_json or "[]")
            tags = parsed if isinstance(parsed, list) else []
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
        tags = set(tags)
        if replacement_photo_id is None:
            tags.add("replacement_pending")
        else:
            item.photo_id = replacement_photo_id
            item.representative_face_id = replacement_face_id
            item.subcluster_id = replacement_subcluster_id
            tags.discard("replacement_pending")
            tags.discard("missing_source")
        item.tags_json = json.dumps(sorted(tags))
        changed += 1
    return changed


def rebuild_subclusters(session: Session, subcluster_ids: set[int]) -> set[int]:
    """Recompute deterministic exemplars and pairwise cosine statistics."""
    rebuilt: set[int] = set()
    for subcluster_id in sorted(subcluster_ids):
        subcluster = session.get(Subcluster, subcluster_id)
        if subcluster is None:
            continue
        members = session.query(SubclusterMember).filter_by(subcluster_id=subcluster_id).order_by(SubclusterMember.face_id).all()
        rows = []
        for member in members:
            face = session.get(Face, member.face_id)
            if face is None or face.embedding_id is None:
                continue
            embedding = session.get(Embedding, face.embedding_id)
            if embedding is None or not embedding.vector:
                continue
            rows.append((face.face_id, np.frombuffer(embedding.vector, dtype=np.float32)))
        subcluster.member_count = len(members)
        exemplar_rows = rows[:8]
        subcluster.exemplar_face_ids = json.dumps([face_id for face_id, _ in exemplar_rows])
        if not rows:
            subcluster.exemplar_face_ids = "[]"
            subcluster.centroid_vector = None
            subcluster.intra_mean = 0.0
            subcluster.intra_std = 0.0
        else:
            vectors = [vector for _, vector in exemplar_rows]
            centroid = np.mean(np.stack(vectors), axis=0).astype(np.float32)
            subcluster.centroid_vector = centroid.tobytes()
            distances = [cosine_distance(a, b) for a, b in combinations(vectors, 2)]
            subcluster.intra_mean = float(np.mean(distances)) if distances else 0.0
            subcluster.intra_std = float(np.std(distances)) if distances else 0.0
        subcluster.status = "inactive" if subcluster.member_count == 0 else "active"
        person = session.get(Person, subcluster.person_id) if subcluster.person_id else None
        if person is not None:
            primary_id = person.primary_subcluster_id
            if primary_id is None:
                primary_id = (
                    session.query(Subcluster.subcluster_id)
                    .filter(Subcluster.person_id == person.person_id)
                    .order_by(Subcluster.subcluster_id)
                    .first()
                )
                primary_id = primary_id[0] if primary_id else None
            if primary_id == subcluster_id:
                person.dynamic_threshold = compute_accept_threshold(
                    subcluster.member_count, subcluster.intra_mean or 0.0, subcluster.intra_std or 0.0
                )
        rebuilt.add(subcluster_id)
    return rebuilt
