"""Database graph cleanup and statistics rebuild helpers for force rescans."""
from __future__ import annotations

import json
from dataclasses import dataclass
from itertools import combinations

import numpy as np
from sqlalchemy.orm import Session

from facevault.core.exemplars import cosine_distance
from facevault.core.threshold import compute_accept_threshold
from facevault.db.models import Body, Embedding, Face, Person, Photo, StagingItem, Subcluster, SubclusterMember


@dataclass(frozen=True)
class RescanRemovalResult:
    photo_id: int
    affected_subcluster_ids: set[int]
    original_path: str
    original_file_hash: str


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
    """Remove the matching photo and all recognition graph rows in the session transaction."""
    # Prefer an exact path match.  Only fall back to hash when no path row
    # exists, preventing a stale hash from deleting an unrelated path.
    photo = session.query(Photo).filter_by(file_path=file_path).first()
    if photo is None:
        photo = session.query(Photo).filter_by(file_hash=file_hash).first()
    if photo is None:
        return None
    photo_id, original_path, original_hash = photo.photo_id, photo.file_path, photo.file_hash
    faces = session.query(Face).filter(Face.photo_id == photo_id).all()
    face_ids = {face.face_id for face in faces}
    memberships = session.query(SubclusterMember).filter(SubclusterMember.face_id.in_(face_ids)).all() if face_ids else []
    subcluster_ids = {member.subcluster_id for member in memberships}

    for item in session.query(StagingItem).filter(StagingItem.resolved_at.is_(None)).all():
        typed_reference = (
            item.photo_id == photo_id
            or item.representative_face_id in face_ids
            or item.subcluster_id in subcluster_ids
        )
        if typed_reference or _payload_references(item.payload_json, face_ids, subcluster_ids):
            # A force rescan must not erase a pending user decision.  The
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
    if subcluster_ids:
        session.query(SubclusterMember).filter(SubclusterMember.face_id.in_(face_ids)).delete(synchronize_session=False)
    session.query(Body).filter(Body.photo_id == photo_id).delete(synchronize_session=False)
    embedding_ids = {face.embedding_id for face in faces if face.embedding_id is not None}
    session.query(Face).filter(Face.photo_id == photo_id).delete(synchronize_session=False)
    session.delete(photo)
    session.flush()
    for embedding_id in embedding_ids:
        if session.query(Face).filter(Face.embedding_id == embedding_id).first() is None:
            embedding = session.get(Embedding, embedding_id)
            if embedding is not None:
                session.delete(embedding)
    return RescanRemovalResult(photo_id, subcluster_ids, original_path, original_hash)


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
