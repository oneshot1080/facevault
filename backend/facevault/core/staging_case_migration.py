"""Normalize historical staging payloads into typed, reviewable records."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from sqlalchemy.orm import Session

from facevault.db.models import Body, Face, Person, Photo, PhotoIdentityAssignment, StagingItem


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
    items = session.query(StagingItem).filter(StagingItem.resolution.is_(None)).order_by(StagingItem.staging_id)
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
            photo.file_path, item.preview_path, item.source_state = str(relinked), str(relinked), "relinked"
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
    try:
        current = Path(photo.file_path).resolve()
        if current.is_file() and current.is_relative_to(output_dir) and _sha256(current) == photo.file_hash:
            return current
    except OSError:
        pass
    if not output_dir.is_dir():
        return None
    for candidate in sorted(path for path in output_dir.rglob("*") if path.is_file()):
        try:
            if candidate.resolve().is_relative_to(preview_root):
                continue
            if _sha256(candidate) == photo.file_hash:
                return candidate.resolve()
        except OSError:
            continue
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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
