"""Normalize historical staging payloads into typed, reviewable records."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from sqlalchemy.orm import Session

from facevault.core.library_paths import is_forbidden_path
from facevault.db.models import Body, Face, Person, Photo, PhotoIdentityAssignment, StagingItem
from facevault.core.staging_media_service import find_managed_hash


@dataclass(frozen=True)
class MigrationSummary:
    normalized: int = 0
    relinked: int = 0
    data_errors: int = 0
    unresolved: int = 0


def normalize_unresolved_staging_cases(session: Session, output_dir: Path, preview_root: Path) -> MigrationSummary:
    """Populate typed fields without resolving or discarding historical items."""
    output_dir = Path(output_dir).resolve()
    preview_root = Path(preview_root).resolve()
    counts = {"normalized": 0, "relinked": 0, "data_errors": 0, "unresolved": 0}
    items = session.query(StagingItem).filter(
        StagingItem.resolution.is_(None),
        StagingItem.review_state.is_(None),
    ).order_by(StagingItem.staging_id)
    for item in items:
        try:
            payload = json.loads(item.payload_json)
            if not isinstance(payload, dict):
                raise ValueError("payload must be an object")
        except (TypeError, ValueError, json.JSONDecodeError):
            item.source_state, item.tags_json, item.review_state = "data_error", json.dumps(["data_error"]), "open"
            counts["data_errors"] += 1
            continue

        photo, face, body = _referenced_media(session, payload)
        item.photo_id = photo.photo_id if photo else _identifier(payload, "photo_id")
        item.representative_face_id = _representative_face_id(session, payload, face)
        item.subcluster_id = _identifier(payload, "subcluster_id", "source_subcluster_id", "candidate_subcluster_id")
        item.preview_path = _preview_path(payload, preview_root)
        item.review_state, item.tags_json = "open", json.dumps(_system_tags(item.item_type))
        relinked = photo is not None and _relink_by_hash(photo, output_dir, preview_root)
        if relinked:
            photo.file_path, item.source_state = str(relinked), "relinked"
            counts["relinked"] += 1
        else:
            item.source_state = "unresolved"
            counts["unresolved"] += 1
        if item.item_type == "body_hint":
            if not _record_body_hint_assignment(session, payload, photo, face, body):
                item.source_state = "data_error"
                item.tags_json = json.dumps(["data_error"])
        counts["normalized"] += 1
    session.flush()
    return MigrationSummary(**counts)


def _referenced_media(session: Session, payload: dict):
    face_id = _identifier(payload, "face_id", "representative_face_id")
    body_id = _identifier(payload, "body_id")
    photo_id = _identifier(payload, "photo_id")
    face = session.get(Face, face_id) if face_id is not None else None
    body = session.get(Body, body_id) if body_id is not None else None
    photo = session.get(Photo, photo_id) if photo_id is not None else None
    if photo is None and face is not None:
        photo = session.get(Photo, face.photo_id)
    if photo is None and body is not None:
        photo = session.get(Photo, body.photo_id)
    return photo, face, body


def _representative_face_id(session: Session, payload: dict, face: Face | None) -> int | None:
    if face is not None:
        return face.face_id
    face_id = _identifier(payload, "representative_face_id")
    if face_id is not None:
        return face_id
    members = payload.get("face_ids") or payload.get("member_face_ids") or _split_member_ids(payload)
    if isinstance(members, list):
        for member in sorted(value for value in members if isinstance(value, int) and not isinstance(value, bool)):
            if session.get(Face, member) is not None:
                return member
    return None


def _split_member_ids(payload: dict) -> list[int]:
    clusters = payload.get("proposed_clusters")
    if not isinstance(clusters, list):
        return []
    return [face_id for cluster in clusters if isinstance(cluster, list) for face_id in cluster]


def _identifier(payload: dict, *names: str) -> int | None:
    for name in names:
        value = payload.get(name)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _preview_path(payload: dict, preview_root: Path) -> str | None:
    value = payload.get("preview_path")
    if not isinstance(value, str) or not value:
        return None
    try:
        resolved = Path(value).resolve()
        return str(resolved) if resolved.is_relative_to(preview_root) else None
    except OSError:
        return None


def _relink_by_hash(photo: Photo, output_dir: Path, preview_root: Path) -> Path | None:
    if photo.file_path:
        try:
            candidate = Path(photo.file_path).resolve()
            if (
                candidate.is_file()
                and not is_forbidden_path(candidate, output_dir)
                and candidate.is_relative_to(output_dir)
                and not candidate.is_relative_to(preview_root)
            ):
                from facevault.core.file_hash import sha256_file
                if sha256_file(candidate) == photo.file_hash:
                    return candidate
        except OSError:
            pass
    return find_managed_hash(output_dir, preview_root, photo.file_hash)


def _system_tags(item_type: str | None) -> list[str]:
    tags = ["ambiguous_match"]
    if item_type in {"unidentified_group", "suggested_person_merge", "suggested_split", "body_hint", "bulk_import_onboarding"}:
        tags.append(item_type)
    return tags


def _record_body_hint_assignment(session: Session, payload: dict, photo: Photo | None, face: Face | None, body: Body | None) -> bool:
    person_id = _identifier(payload, "person_id", "candidate_person_id", "suggested_person_id")
    if person_id is None or photo is None:
        return False
    person = session.get(Person, person_id)
    body_id = _identifier(payload, "body_id")
    face_id = _identifier(payload, "face_id")
    if person is None or (body_id is not None and body is None) or (face_id is not None and face is None):
        return False
    if (body is not None and body.photo_id != photo.photo_id) or (face is not None and face.photo_id != photo.photo_id):
        return False
    exists = session.query(PhotoIdentityAssignment).filter_by(
        photo_id=photo.photo_id, person_id=person.person_id, evidence_type="body_hint", body_id=body_id, face_id=face_id,
    ).first()
    if exists is None:
        session.add(PhotoIdentityAssignment(
            photo_id=photo.photo_id, person_id=person.person_id, evidence_type="body_hint", body_id=body_id,
            face_id=face_id, assignment_method="staging_migration",
        ))
    return True


def reconcile_unidentified_subclusters(session: Session) -> dict[str, int]:
    """Ensure subclusters without person_id are marked 'unidentified' and have staging items.
    Also resolves orphaned staging items whose faces or photos were permanently deleted."""
    from datetime import datetime
    from facevault.db.models import Subcluster, SubclusterMember

    reconciled = {"status_updated": 0, "staging_created": 0, "orphans_resolved": 0}

    # 1. Update subclusters with person_id=None to status='unidentified'
    active_no_person = (
        session.query(Subcluster)
        .filter(Subcluster.person_id.is_(None), Subcluster.status == "active")
        .all()
    )
    for sub in active_no_person:
        sub.status = "unidentified"
        reconciled["status_updated"] += 1

    # 2. Ensure each active/unidentified subcluster with person_id=None and member_count > 0 has a StagingItem
    unidentified_subs = (
        session.query(Subcluster)
        .filter(
            Subcluster.person_id.is_(None),
            Subcluster.member_count > 0,
            Subcluster.status.notin_(["dismissed", "ignored", "inactive"]),
        )
        .all()
    )
    for sub in unidentified_subs:
        existing_item = (
            session.query(StagingItem)
            .filter(StagingItem.subcluster_id == sub.subcluster_id)
            .first()
        )
        if existing_item is not None:
            continue

        # Find representative face
        rep_face = None
        members = session.query(SubclusterMember).filter_by(subcluster_id=sub.subcluster_id).all()
        for m in members:
            f = session.get(Face, m.face_id)
            if f is not None:
                rep_face = f
                break

        if rep_face is None and sub.exemplar_face_ids:
            try:
                ex_ids = json.loads(sub.exemplar_face_ids)
                for fid in ex_ids:
                    f = session.get(Face, fid)
                    if f is not None:
                        rep_face = f
                        break
            except Exception:
                pass

        if rep_face is None:
            continue

        item = StagingItem(
            item_type="unidentified_group",
            payload_json=json.dumps({
                "subcluster_id": sub.subcluster_id,
                "face_id": rep_face.face_id,
                "member_count": sub.member_count,
            }),
            photo_id=rep_face.photo_id,
            representative_face_id=rep_face.face_id,
            subcluster_id=sub.subcluster_id,
            review_state="open",
            tags_json=json.dumps(["unidentified"]),
        )
        session.add(item)
        reconciled["staging_created"] += 1

    # 3. Resolve orphaned staging items
    open_items = session.query(StagingItem).filter(StagingItem.resolution.is_(None)).all()
    for it in open_items:
        try:
            payload = json.loads(it.payload_json) if it.payload_json else {}
        except Exception:
            payload = {}
        fid = it.representative_face_id or payload.get("face_id")
        pid = it.photo_id or payload.get("photo_id")
        face = session.get(Face, fid) if fid else None
        photo = session.get(Photo, pid) if pid else None
        if it.item_type == "unidentified_group":
            sub_id = it.subcluster_id or payload.get("subcluster_id")
            sub = session.get(Subcluster, sub_id) if sub_id else None
            if sub is None or (sub.member_count or 0) == 0:
                it.resolution = "orphaned"
                it.resolved_at = datetime.utcnow()
                it.review_state = "resolved"
                reconciled["orphans_resolved"] += 1
            elif sub.person_id is not None and sub.status == "active":
                it.resolution = f"auto_assigned:{sub.person_id}"
                it.resolved_at = datetime.utcnow()
                it.review_state = "resolved"
                reconciled["orphans_resolved"] += 1
        elif not face and not photo and it.item_type in {"uncertain_face", "body_hint"}:
            it.resolution = "orphaned"
            it.resolved_at = datetime.utcnow()
            it.review_state = "resolved"
            reconciled["orphans_resolved"] += 1

    session.flush()
    return reconciled

