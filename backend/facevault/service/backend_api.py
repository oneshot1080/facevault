"""Transport-independent synchronous backend behavior."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import uuid

import numpy as np

from facevault.config import (
    Config,
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    normalized_path,
    validate_folder_sets,
    validate_setting,
)
from facevault.core.file_hash import sha256_file
from facevault.core.library_paths import is_forbidden_path, managed_scan_exclusions, to_extended_path
from facevault.db.database import get_session
from facevault.db.models import Person, Photo, Subcluster
from facevault.service.inference_engine_cache import InferenceEngineCache


logger = logging.getLogger(__name__)
_UNSET = object()


class ValidationError(Exception):
    """The caller supplied an invalid value."""


class NotFoundError(Exception):
    """The requested resource does not exist."""


class InternalApiError(Exception):
    """A request failed for a reason that must not be disclosed."""


def is_excluded(path: Path, exclude_paths: list[Path] | set[Path]) -> bool:
    try:
        resolved_path = normalized_path(path)
        for excluded in exclude_paths:
            resolved_excluded = normalized_path(excluded)
            if resolved_path == resolved_excluded or resolved_path.is_relative_to(resolved_excluded):
                return True
    except Exception:
        pass
    return False


def _parse_scan_depth(value: str | None) -> int | None:
    if value is None or value.strip().lower() == "all":
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _iter_scan_files(
    paths: list[Path],
    exclude_paths: list[Path],
    max_depth: int | None,
    cancel_event: threading.Event | None,
):
    for path in paths:
        if cancel_event and cancel_event.is_set():
            return
        if is_excluded(path, exclude_paths):
            continue
        if path.is_file():
            if path.suffix.lower() in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
                yield path
            continue
        if not path.is_dir():
            continue
        for root, directories, files in os.walk(path):
            if cancel_event and cancel_event.is_set():
                return
            root_path = Path(root)
            depth = len(root_path.relative_to(path).parts)
            directories[:] = sorted(
                directory
                for directory in directories
                if (max_depth is None or depth < max_depth)
                and not is_excluded(root_path / directory, exclude_paths)
            )
            for filename in sorted(files):
                file_path = root_path / filename
                if (
                    file_path.suffix.lower() in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS
                    and not is_excluded(file_path, exclude_paths)
                ):
                    yield file_path


def _validate_person_name(name: str, session, exclude_id: int | None = None) -> str | None:
    query = session.query(Person).filter(Person.status != "merged")
    if exclude_id is not None:
        query = query.filter(Person.person_id != exclude_id)
    existing_names = [p.display_name for p in query.all() if p.display_name]
    try:
        from facevault.core.library_paths import validate_person_directory_name
        validate_person_directory_name(name, existing_names=existing_names)
    except ValueError as exc:
        return str(exc)
    return None


def _cleanup_copied_sample(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
        parent = path.parent
        for _ in range(3):
            if not parent.exists() or any(parent.iterdir()):
                break
            parent.rmdir()
            parent = parent.parent
    except OSError:
        logger.warning("Unable to clean failed person sample")


def _staging_payload_for_display(session, item) -> dict:
    from facevault.db.models import Face, Subcluster, SubclusterMember

    try:
        payload = json.loads(item.payload_json)
    except json.JSONDecodeError:
        return {
            "review_reason": "invalid_payload",
            "preview_path": "",
            "preview_unavailable": True,
        }
    face_id = payload.get("face_id")
    if face_id is None and item.item_type == "suggested_split":
        groups = payload.get("proposed_clusters") or []
        if groups and groups[0]:
            face_id = groups[0][0]
    if face_id is None and item.item_type == "bulk_import_onboarding":
        face_ids = payload.get("face_ids") or []
        if face_ids:
            face_id = face_ids[0]
    if face_id is None and item.representative_face_id:
        face_id = item.representative_face_id
    if face_id is None and (item.item_type == "unidentified_group" or item.subcluster_id is not None or payload.get("subcluster_id")):
        sub_id = item.subcluster_id or payload.get("subcluster_id")
        if sub_id:
            member = session.query(SubclusterMember).filter_by(subcluster_id=sub_id).first()
            if member:
                face_id = member.face_id
    face = session.get(Face, face_id) if face_id else None
    photo_id = face.photo_id if face else (item.photo_id or payload.get("photo_id"))
    photo = session.get(Photo, photo_id) if photo_id is not None else None
    if photo is None and item.item_type == "suggested_person_merge":
        for person_id in (payload.get("person_id_1"), payload.get("person_id_2")):
            subcluster = session.query(Subcluster).filter_by(person_id=person_id, status="active").first()
            if subcluster is None:
                continue
            member = session.query(SubclusterMember).filter_by(subcluster_id=subcluster.subcluster_id).first()
            merge_face = session.get(Face, member.face_id) if member else None
            photo = session.get(Photo, merge_face.photo_id) if merge_face else None
            if photo is not None:
                break
    original_path = ""
    is_video = False
    video_exts = {".mp4", ".avi", ".mov", ".mkv", ".flv", ".webm", ".wmv", ".m4v", ".3gp", ".mpg", ".mpeg"}
    if photo is not None:
        raw_path = photo.file_path
        if not Path(raw_path).is_file():
            from facevault.db.models import PhotoLocation
            for loc in session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).all():
                if Path(loc.path).is_file():
                    raw_path = loc.path
                    photo.file_path = loc.path
                    break
        original_path = raw_path
        is_video = Path(original_path).suffix.lower() in video_exts

    preview_path = ""
    if item.preview_path and Path(item.preview_path).is_file():
        if Path(item.preview_path).suffix.lower() not in video_exts:
            preview_path = item.preview_path

    if not preview_path:
        try:
            from facevault.core.staging_media_service import StagingMediaService
            from facevault.config import Config
            service = StagingMediaService(session, Config(session))
            generated = service.ensure_preview(item)
            if generated and generated.is_file():
                preview_path = str(generated)
                item.preview_path = preview_path
        except Exception:
            pass

    if not preview_path and photo is not None:
        file_path_str = photo.file_path
        if Path(file_path_str).is_file() and Path(file_path_str).suffix.lower() not in video_exts:
            preview_path = file_path_str

    payload["original_path"] = original_path
    payload["is_video"] = is_video
    if face is not None and all(v is not None for v in (face.bbox_x, face.bbox_y, face.bbox_w, face.bbox_h)):
        payload["face_bbox"] = [face.bbox_x, face.bbox_y, face.bbox_w, face.bbox_h]

    payload["preview_path"] = preview_path
    payload["preview_unavailable"] = not (preview_path and Path(preview_path).is_file())
    if item.item_type == "uncertain_face":
        payload.setdefault(
            "review_reason",
            "low_quality_face" if payload.get("quality_score") is not None else "ambiguous_identity_match",
        )
    if item.item_type == "unidentified_group":
        sub_id = item.subcluster_id or payload.get("subcluster_id")
        subcluster = session.get(Subcluster, sub_id) if sub_id else None
        payload["member_count"] = subcluster.member_count if subcluster else payload.get("member_count", 0)
    return payload


def _staging_payload(item) -> dict:
    try:
        value = json.loads(item.payload_json)
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _staging_tags(tags_json: str | None) -> list[str]:
    try:
        value = json.loads(tags_json or "[]")
        return [str(tag) for tag in value] if isinstance(value, list) else []
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _matches_staging_tags(tags_json: str | None, requested: set[str], mode: str) -> bool:
    tags = set(_staging_tags(tags_json))
    return requested.issubset(tags) if mode != "any" else bool(tags & requested)


def _resolution_person(session, resolution: str):
    if resolution.startswith("create:"):
        name = resolution[7:].strip()
        if not name:
            raise ValueError("A person name is required")
        person = session.query(Person).filter_by(display_name=name, status="active").first()
        if person is None:
            person = Person(display_name=name, status="active")
            session.add(person)
            session.flush()
        return person
    if resolution.startswith("assign:"):
        try:
            person_id = int(resolution[7:])
        except ValueError as exc:
            raise ValueError("Target person not found") from exc
        person = session.get(Person, person_id)
        if person is None or person.status != "active":
            raise ValueError("Target person not found")
        return person
    return None


def _delete_staging_preview(session, item) -> None:
    preview = Path(item.preview_path) if item.preview_path else None
    if preview is not None:
        try:
            if preview.resolve().is_relative_to(Config(session).staging_preview_dir.resolve()):
                preview.unlink(missing_ok=True)
        except OSError:
            pass
    item.preview_path = None


def _resolve_split(session, item, resolution: str) -> None:
    from facevault.db.models import Embedding, Face, Subcluster, SubclusterMember

    payload = json.loads(item.payload_json)
    request = json.loads(resolution[6:])
    groups = payload.get("proposed_clusters", [])
    destinations = request.get("destinations", [])
    if len(groups) != 2 or len(destinations) != 2:
        raise ValueError("A split requires exactly two proposed groups and destinations")
    source = session.get(Subcluster, payload.get("source_subcluster_id"))
    if source is None:
        raise ValueError("Source subcluster not found")

    for face_ids, destination in zip(groups, destinations):
        if destination.get("type") == "existing":
            person = session.get(Person, int(destination.get("person_id", 0)))
            if person is None or person.status != "active":
                raise ValueError("Split target person not found")
        elif destination.get("type") == "new":
            name = str(destination.get("name", "")).strip()
            if not name:
                raise ValueError("A name is required for a new split person")
            person = session.query(Person).filter_by(display_name=name, status="active").first()
            if person is None:
                person = Person(display_name=name, status="active")
                session.add(person)
                session.flush()
        else:
            raise ValueError("Invalid split destination")

        faces = [session.get(Face, int(face_id)) for face_id in face_ids]
        if not faces or any(face is None or face.embedding_id is None for face in faces):
            raise ValueError("Split faces must have embeddings")
        vectors = []
        for face in faces:
            embedding = session.get(Embedding, face.embedding_id)
            if embedding is None:
                raise ValueError("Split face embedding is unavailable")
            vectors.append(np.frombuffer(embedding.vector, dtype=np.float32))
        centroid = np.mean(np.vstack(vectors), axis=0).astype(np.float32)
        target = Subcluster(
            person_id=person.person_id,
            exemplar_face_ids=json.dumps([face.face_id for face in faces][:8]),
            centroid_vector=centroid.tobytes(),
            member_count=len(faces),
            intra_mean=0.0,
            intra_std=0.0,
            status="active",
        )
        session.add(target)
        session.flush()
        if person.primary_subcluster_id is None:
            person.primary_subcluster_id = target.subcluster_id
        for face in faces:
            session.query(SubclusterMember).filter_by(
                subcluster_id=source.subcluster_id, face_id=face.face_id
            ).delete(synchronize_session=False)
            session.add(SubclusterMember(
                subcluster_id=target.subcluster_id,
                face_id=face.face_id,
                distance_to_nearest_exemplar=0.0,
                assignment_method="manual_split",
            ))

    remaining = session.query(SubclusterMember).filter_by(subcluster_id=source.subcluster_id).count()
    source.member_count = remaining
    if remaining == 0:
        source.status = "inactive"
    payload["split_applied"] = True
    item.payload_json = json.dumps(payload)


class BackendApi:
    """Concrete façade used by the local HTTP transport."""

    def __init__(self, session_factory=None):
        self._session_factory = session_factory or get_session
        self._engine_cache = InferenceEngineCache()
        self._operations: dict[str, dict] = {}
        self._operations_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._operation_threads: dict[str, threading.Thread] = {}
        self._active_scan_id: str | None = None

    def _update_operation(self, op_id: str, **updates) -> None:
        with self._operations_lock:
            if op_id in self._operations:
                self._operations[op_id].update(updates)

    def _get_engines(self, backend, device_id):
        return self._engine_cache.get(backend, device_id)

    def get_config(self) -> dict:
        session = self._session_factory()
        try:
            cfg = Config(session)
            settings = {}
            for key in [
                "output_dir",
                "threshold_preset",
                "gpu_backend",
                "scan_depth",
            ]:
                value = cfg.get(key)
                if value:
                    settings[key] = value
            return {"settings": settings}
        finally:
            session.close()

    def update_config(self, settings: dict[str, str]) -> dict:
        session = self._session_factory()
        try:
            cfg = Config(session)
            validated = {key: validate_setting(key, value) for key, value in settings.items()}
            watched = validated.get("watched_folders", cfg.get("watched_folders") or "").split(",")
            excluded = validated.get("exclude_folders", cfg.get("exclude_folders") or "").split(",")
            output = validated.get("output_dir", cfg.get("output_dir") or "")
            validate_folder_sets(watched, excluded, output)
            before = {key: cfg.get(key) for key in validated}
            for key, value in validated.items():
                cfg.set(key, value, commit=False)
            after = {key: cfg.get(key) or "" for key in validated}
            from facevault.core.event_log_repo import EventLogRepository

            EventLogRepository(session).add_log(
                "config_changed",
                "user",
                "config",
                0,
                {"reason": "user_config_update", "keys": sorted(validated)},
                before_state=before,
                after_state=after,
            )
            session.commit()
            if {"gpu_backend", "gpu_device_id"} & set(validated):
                self._engine_cache.invalidate()
            return {"settings": after}
        except ValueError as exc:
            session.rollback()
            raise ValidationError(str(exc)) from exc
        except Exception as exc:
            session.rollback()
            raise InternalApiError("Internal server error") from exc
        finally:
            session.close()

    def get_dashboard(self) -> dict:
        session = self._session_factory()
        try:
            from facevault.db.models import EventLog, StagingItem

            total_photos = session.query(Photo).count()
            active_persons = session.query(Person).filter(
                Person.status != "deleted",
                ~Person.display_name.in_(["DoNot_Scan", "Others", "donot_scan", "others"]),
            ).count()
            corrupt = session.query(Photo).filter(Photo.status == "corrupt").count()
            staging_count = session.query(StagingItem).filter(StagingItem.resolution == None).count()
            today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            moved_today = session.query(EventLog).filter(
                EventLog.ts >= today_start,
                EventLog.event_type.in_(["face_deleted", "exemplar_replaced", "person_created"]),
            ).count()
            recent_logs = session.query(EventLog).order_by(EventLog.ts.desc()).limit(10).all()
            db_path = Path.home() / ".facevault" / "facevault.db"
            return {
                "totalPhotos": total_photos,
                "activePersons": active_persons,
                "stagingItemsCount": staging_count,
                "corruptPhotos": corrupt,
                "dbSizeBytes": f"{db_path.stat().st_size / (1024 * 1024):.2f} MB" if db_path.exists() else "0 MB",
                "recentLogsSummary": [
                    f"[{log.ts.strftime('%H:%M')}] {log.event_type}: {log.actor}" for log in recent_logs
                ],
                "movedToday": moved_today,
            }
        finally:
            session.close()

    def get_staging_items(
        self,
        filter_type: str,
        tags: list[str],
        tag_mode: str,
        source_state: str,
        limit: int,
        offset: int,
    ) -> dict:
        session = self._session_factory()
        try:
            from facevault.db.models import StagingItem, Subcluster

            query = session.query(StagingItem).filter(StagingItem.resolution == None)
            if filter_type not in {"all", ""}:
                query = query.filter_by(item_type=filter_type)
            if source_state:
                query = query.filter(StagingItem.source_state == source_state)
            requested_tags = set(tags)
            if requested_tags:
                candidates = query.order_by(StagingItem.created_at, StagingItem.staging_id).all()
                filtered = [
                    item for item in candidates
                    if _matches_staging_tags(item.tags_json, requested_tags, tag_mode)
                ]
                total = len(filtered)
                items = filtered[offset:offset + limit]
            else:
                total = query.count()
                items = (
                    query.order_by(StagingItem.created_at, StagingItem.staging_id)
                    .limit(limit)
                    .offset(offset)
                    .all()
                )
            result = []
            for item in items:
                if item.item_type == "unidentified_group":
                    try:
                        p_data = json.loads(item.payload_json) if item.payload_json else {}
                    except Exception:
                        p_data = {}
                    sub_id = item.subcluster_id or p_data.get("subcluster_id")
                    sub = session.get(Subcluster, sub_id) if sub_id else None
                    if sub is None or (sub.member_count or 0) == 0:
                        item.resolution = "orphaned"
                        item.resolved_at = datetime.utcnow()
                        item.review_state = "resolved"
                        continue
                    if sub.person_id is not None and sub.status == "active":
                        item.resolution = f"auto_assigned:{sub.person_id}"
                        item.resolved_at = datetime.utcnow()
                        item.review_state = "resolved"
                        continue

                display = _staging_payload_for_display(session, item)
                display["source_state"] = item.source_state or display.get("source_state", "")
                display["tags"] = _staging_tags(item.tags_json)
                result.append({
                    "id": item.staging_id,
                    "itemType": item.item_type,
                    "payloadJson": json.dumps(display),
                    "createdAt": item.created_at.isoformat() if item.created_at else "",
                    "photoId": item.photo_id or 0,
                    "representativeFaceId": item.representative_face_id or 0,
                    "previewPath": display.get("preview_path", ""),
                    "sourceState": display["source_state"],
                    "tags": display["tags"],
                    "reviewState": item.review_state or "",
                })
            if session.dirty:
                try:
                    session.commit()
                except Exception:
                    session.rollback()
            return {"items": result, "limit": limit, "offset": offset, "total": total}
        finally:
            session.close()

    def resolve_staging_items(self, staging_ids: list[int], resolution: str) -> dict:
        session = self._session_factory()
        allocation_results = []
        try:
            from facevault.core.staging_allocation_service import StagingAllocationService
            from facevault.db.models import Face, PhotoIdentityAssignment, StagingItem, Subcluster

            planner = StagingAllocationService(session)
            for staging_id in staging_ids:
                item = session.get(StagingItem, staging_id)
                if item is None:
                    continue
                if resolution in {"dismiss", "ignored", "rejected"}:
                    _delete_staging_preview(session, item)
                    sub_id = item.subcluster_id or _staging_payload(item).get("subcluster_id")
                    if sub_id:
                        subcluster = session.get(Subcluster, sub_id)
                        if subcluster is not None:
                            subcluster.status = "dismissed"
                else:
                    payload = _staging_payload(item)
                    person = _resolution_person(session, resolution)
                    if item.item_type == "suggested_split" and resolution.startswith("split:"):
                        _resolve_split(session, item, resolution)
                        for face_ids in payload.get("proposed_clusters", []):
                            for face_id in face_ids:
                                face = session.get(Face, face_id)
                                if face is not None:
                                    allocation_results.append(planner.allocate_photo(face.photo_id))
                    elif item.item_type == "unidentified_group":
                        sub_id = item.subcluster_id or payload.get("subcluster_id")
                        subcluster = session.get(Subcluster, sub_id) if sub_id else None
                        if subcluster is None:
                            item.resolution = "orphaned"
                            item.resolved_at = datetime.utcnow()
                            item.review_state = "resolved"
                            continue
                        if subcluster.status == "inactive" or (subcluster.member_count or 0) == 0:
                            item.resolution = "inactive"
                            item.resolved_at = datetime.utcnow()
                            item.review_state = "resolved"
                            continue
                        if person is not None:
                            subcluster.person_id, subcluster.status = person.person_id, "active"
                            if person.primary_subcluster_id is None:
                                person.primary_subcluster_id = subcluster.subcluster_id
                            results = planner.allocate_group(subcluster.subcluster_id, person.person_id)
                            allocation_results.extend(results)
                            errors = [result.error for result in results if result.error]
                            if errors:
                                raise ValueError(errors[0])
                        elif resolution in {"accepted"} and subcluster.person_id:
                            results = planner.allocate_group(subcluster.subcluster_id, subcluster.person_id)
                            allocation_results.extend(results)
                            errors = [result.error for result in results if result.error]
                            if errors:
                                raise ValueError(errors[0])
                    elif person is not None and item.item_type in {"body_hint", "uncertain_face"}:
                        photo_id = item.photo_id or payload.get("photo_id")
                        face_id = item.representative_face_id or payload.get("face_id")
                        if photo_id is None and face_id:
                            face = session.get(Face, face_id)
                            photo_id = face.photo_id if face else None
                        if photo_id is None:
                            raise ValueError("Staging photo is unavailable")
                        exists = session.query(PhotoIdentityAssignment).filter_by(
                            photo_id=photo_id,
                            person_id=person.person_id,
                            evidence_type="body_hint",
                            face_id=face_id,
                        ).first()
                        if exists is None:
                            session.add(PhotoIdentityAssignment(
                                photo_id=photo_id,
                                person_id=person.person_id,
                                evidence_type="body_hint",
                                face_id=face_id,
                                assignment_method="staging_resolution",
                            ))
                        if item.item_type == "uncertain_face" and face_id:
                            f = session.get(Face, face_id)
                            if f and f.embedding_id:
                                from facevault.db.models import Embedding
                                emb_row = session.get(Embedding, f.embedding_id)
                                if emb_row and emb_row.vector:
                                    emb_v = np.frombuffer(emb_row.vector, dtype=np.float32)
                                    from facevault.core.assignment import assign_face_to_person_subclusters
                                    cfg = Config(session)
                                    assign_face_to_person_subclusters(
                                        session,
                                        person,
                                        f,
                                        emb_v,
                                        max_exemplars=cfg.max_exemplars,
                                        split_threshold=cfg.subcluster_split_threshold,
                                    )
                        result = planner.allocate_photo(photo_id)
                        allocation_results.append(result)
                        if result.error:
                            raise ValueError(result.error)
                    elif person is not None and item.item_type == "bulk_import_onboarding":
                        subcluster = session.get(Subcluster, item.subcluster_id or payload.get("subcluster_id"))
                        if subcluster is None:
                            item.resolution = "orphaned"
                            item.resolved_at = datetime.utcnow()
                            item.review_state = "resolved"
                            continue
                        subcluster.person_id, subcluster.status = person.person_id, "active"
                        results = planner.allocate_group(subcluster.subcluster_id, person.person_id)
                        allocation_results.extend(results)
                        errors = [result.error for result in results if result.error]
                        if errors:
                            raise ValueError(errors[0])
                item.resolution, item.resolved_at = resolution, datetime.utcnow()
                item.review_state = "resolved"
            session.commit()
            planner.complete_allocations(allocation_results)
            return {"success": True, "message": "Resolved staging items successfully."}
        except Exception as exc:
            planner = locals().get("planner")
            if planner is not None:
                planner.rollback_allocations(allocation_results)
            session.rollback()
            if isinstance(exc, ValueError):
                raise ValidationError(str(exc)) from exc
            raise InternalApiError("Internal server error") from exc
        finally:
            session.close()

    def auto_classify_staging(self) -> dict:
        session = self._session_factory()
        try:
            from facevault.db.models import StagingItem, Subcluster, SubclusterMember, Face, Embedding
            from facevault.core.exemplars import cosine_distance
            from facevault.core.threshold import DEFAULT_THRESHOLD, compute_accept_threshold
            from facevault.core.loader import load_active_subclusters_with_exemplars

            versioned_subs = {}

            def person_subs_for(model_version_id):
                if model_version_id is None:
                    return [], {}
                if model_version_id not in versioned_subs:
                    active_subs = load_active_subclusters_with_exemplars(session, model_version_id)
                    person_subs = [(sub, exs) for sub, exs in active_subs if sub.person_id is not None and exs]
                    thresholds = {
                        sub.subcluster_id: compute_accept_threshold(
                            sub.member_count or len(exs), sub.intra_mean or DEFAULT_THRESHOLD,
                            sub.intra_std or 0.0, k=1.5,
                        )
                        for sub, exs in person_subs
                    }
                    versioned_subs[model_version_id] = (person_subs, thresholds)
                return versioned_subs[model_version_id]

            unresolved = (
                session.query(StagingItem)
                .filter(StagingItem.resolution.is_(None))
                .order_by(StagingItem.created_at, StagingItem.staging_id)
                .all()
            )

            if not unresolved:
                return {
                    "success": True,
                    "classifiedCount": 0,
                    "remainingCount": 0,
                    "message": "No unresolved staging items found.",
                }

            matched_by_person: dict[int, list[int]] = {}

            for item in unresolved:
                payload = _staging_payload(item)
                target_person_id = None

                if item.item_type in {"uncertain_face", "body_hint"}:
                    face_id = item.representative_face_id or payload.get("face_id")
                    if face_id:
                        face = session.get(Face, face_id)
                        if face and face.embedding_id:
                            emb_record = session.get(Embedding, face.embedding_id)
                            if emb_record and emb_record.vector and emb_record.model_version_id is not None:
                                emb = np.frombuffer(emb_record.vector, dtype=np.float32)
                                person_subs, sub_thresholds = person_subs_for(emb_record.model_version_id)
                                best_dist = 1.0
                                best_sub = None
                                for sub, exs in person_subs:
                                    for ex in exs:
                                        d = cosine_distance(emb, ex)
                                        if d < best_dist:
                                            best_dist = d
                                            best_sub = sub
                                if best_sub and best_dist <= sub_thresholds.get(best_sub.subcluster_id, DEFAULT_THRESHOLD):
                                    target_person_id = best_sub.person_id

                elif item.item_type in {"unidentified_group", "bulk_import_onboarding"}:
                    sub_id = item.subcluster_id or payload.get("subcluster_id")
                    if sub_id:
                        group_sub = session.get(Subcluster, sub_id)
                        if group_sub and (group_sub.status != "inactive"):
                            members = session.query(SubclusterMember).filter_by(subcluster_id=sub_id).all()
                            group_embs = []
                            for m in members:
                                f = session.get(Face, m.face_id)
                                if f and f.embedding_id:
                                    rec = session.get(Embedding, f.embedding_id)
                                    if rec and rec.vector:
                                        if rec.model_version_id is not None:
                                            group_embs.append((np.frombuffer(rec.vector, dtype=np.float32), rec.model_version_id))

                            if group_embs:
                                best_match_count = 0
                                best_sub = None
                                best_avg_dist = 1.0

                                candidate_dists = {}
                                for g_emb, model_version_id in group_embs:
                                    person_subs, sub_thresholds = person_subs_for(model_version_id)
                                    for sub, exs in person_subs:
                                        candidate_dists.setdefault(
                                            sub.subcluster_id, (sub, sub_thresholds[sub.subcluster_id], [])
                                        )[2].append(min(cosine_distance(g_emb, ex) for ex in exs))

                                for sub, thresh, dists in candidate_dists.values():
                                    matching_faces = sum(1 for d in dists if d <= thresh)
                                    avg_dist = float(np.mean(dists))

                                    if matching_faces >= max(1, len(group_embs) * 0.6) and avg_dist <= thresh:
                                        if matching_faces > best_match_count or (matching_faces == best_match_count and avg_dist < best_avg_dist):
                                            best_match_count = matching_faces
                                            best_avg_dist = avg_dist
                                            best_sub = sub

                                if best_sub is not None:
                                    target_person_id = best_sub.person_id

                if target_person_id is not None:
                    matched_by_person.setdefault(target_person_id, []).append(item.staging_id)

        finally:
            session.close()

        total_classified = 0
        for person_id, staging_ids in matched_by_person.items():
            try:
                res = self.resolve_staging_items(staging_ids, f"assign:{person_id}")
                if res.get("success"):
                    total_classified += len(staging_ids)
            except Exception as exc:
                logger.warning("Failed to auto-resolve items for person %d: %s", person_id, exc)

        session2 = self._session_factory()
        try:
            from facevault.db.models import StagingItem
            remaining = session2.query(StagingItem).filter(StagingItem.resolution.is_(None)).count()
        finally:
            session2.close()

        return {
            "success": True,
            "classifiedCount": total_classified,
            "remainingCount": remaining,
            "message": f"Successfully auto-classified {total_classified} item(s) to known persons. {remaining} item(s) remaining.",
        }

    def check_staging_replacement(self, staging_id: int, replacement_path: str) -> dict:
        session = self._session_factory()
        try:
            from facevault.core.staging_media_service import StagingMediaService
            from facevault.db.models import StagingItem

            item = session.get(StagingItem, staging_id)
            if item is None:
                raise NotFoundError("Staging item not found")
            check = StagingMediaService(session, Config(session)).check_replacement(item, Path(replacement_path))
            return {
                "accepted": check.accepted,
                "confirmationRequired": check.confirmation_required,
                "distance": check.distance or 0.0,
                "message": "",
            }
        finally:
            session.close()

    def attach_staging_replacement(self, staging_id: int, replacement_path: str, confirmed: bool) -> dict:
        session = self._session_factory()
        try:
            from facevault.core.staging_media_service import StagingMediaService
            from facevault.db.models import StagingItem

            item = session.get(StagingItem, staging_id)
            if item is None:
                raise NotFoundError("Staging item not found")
            if item.resolved_at is not None or item.resolution:
                raise ValidationError("Resolved staging items cannot accept replacements")
            result = StagingMediaService(session, Config(session)).attach_replacement(
                item, Path(replacement_path), confirmed
            )
            if result.state == "replacement_rejected":
                raise ValidationError("Replacement was rejected")
            item.review_state = "replacement_pending"
            session.commit()
            return {"success": True, "message": "Replacement attached; review remains pending."}
        except (ValidationError, NotFoundError):
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise InternalApiError("Internal server error") from exc
        finally:
            session.close()

    def get_persons(self) -> dict:
        session = self._session_factory()
        try:
            persons = session.query(Person).filter(
                Person.status == "active",
                ~Person.display_name.in_(["DoNot_Scan", "Others", "donot_scan", "others"]),
            ).all()
            items = []
            for person in persons:
                from facevault.db.models import Face, Photo, Subcluster, SubclusterMember

                subclusters = session.query(Subcluster).filter(
                    Subcluster.person_id == person.person_id,
                    Subcluster.status == "active",
                ).all()
                sub_ids = [subcluster.subcluster_id for subcluster in subclusters]
                photo_paths = []
                faces = []
                sample_count = 0
                if sub_ids:
                    members = session.query(SubclusterMember).filter(
                        SubclusterMember.subcluster_id.in_(sub_ids)
                    ).all()
                    face_ids = [member.face_id for member in members]
                    sample_count = len(face_ids)
                    if face_ids:
                        db_faces = session.query(Face).filter(Face.face_id.in_(face_ids)).all()
                        photo_ids = [face.photo_id for face in db_faces]
                        db_photos = session.query(Photo).filter(Photo.photo_id.in_(photo_ids)).all()
                        photo_map = {}
                        from facevault.db.models import PhotoLocation
                        for photo in db_photos:
                            p_path = photo.file_path
                            if not p_path or not Path(p_path).is_file():
                                for loc in session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).all():
                                    if loc.path and Path(loc.path).is_file():
                                        p_path = loc.path
                                        photo.file_path = loc.path
                                        break
                            photo_map[photo.photo_id] = p_path or photo.file_path

                        video_exts = {".mp4", ".avi", ".mov", ".mkv", ".flv", ".webm", ".wmv", ".m4v", ".mpg", ".mpeg", ".3gp"}
                        def _path_sort_key(p: str) -> tuple:
                            if not p:
                                return (3, 0)
                            p_obj = Path(p)
                            exists = p_obj.is_file()
                            is_vid = p_obj.suffix.lower() in video_exts
                            if exists and not is_vid:
                                return (0, 0)
                            if exists and is_vid:
                                return (1, 0)
                            if not is_vid:
                                return (2, 0)
                            return (2, 1)

                        photo_paths = sorted(list(photo_map.values()), key=_path_sort_key)
                        for face in db_faces:
                            path = photo_map.get(face.photo_id, "")
                            if path:
                                faces.append({
                                    "faceId": face.face_id,
                                    "photoPath": path,
                                    "bboxX": face.bbox_x or 0.0,
                                    "bboxY": face.bbox_y or 0.0,
                                    "bboxW": face.bbox_w or 0.0,
                                    "bboxH": face.bbox_h or 0.0,
                                })
                dynamic_threshold = person.dynamic_threshold
                if not dynamic_threshold or dynamic_threshold <= 0.0:
                    from facevault.core.threshold import DEFAULT_THRESHOLD, compute_accept_threshold

                    subcluster = None
                    if sub_ids and person.primary_subcluster_id:
                        subcluster = next(
                            (value for value in subclusters if value.subcluster_id == person.primary_subcluster_id),
                            None,
                        )
                    if subcluster is None and subclusters:
                        subcluster = subclusters[0]
                    if subcluster is not None:
                        dynamic_threshold = compute_accept_threshold(
                            subcluster.member_count or 0,
                            subcluster.intra_mean or 0.0,
                            subcluster.intra_std or 0.0,
                        )
                    if not dynamic_threshold or dynamic_threshold <= 0.0:
                        dynamic_threshold = DEFAULT_THRESHOLD
                items.append({
                    "id": person.person_id,
                    "name": person.display_name or "",
                    "sampleCount": sample_count,
                    "averageSimilarity": person.average_similarity or 0.0,
                    "customThreshold": person.custom_threshold if person.custom_threshold is not None else -1.0,
                    "dynamicThreshold": dynamic_threshold,
                    "clusterThresholdsJson": getattr(person, "dynamic_cluster_thresholds", "") or "",
                    "photoPaths": photo_paths,
                    "faces": faces,
                })
            return {"items": items}
        finally:
            session.close()

    def update_person(self, person_id: int, *, name: str | None = None, custom_threshold=_UNSET) -> dict:
        session = self._session_factory()
        try:
            person = session.get(Person, person_id)
            if person is None:
                raise NotFoundError("Person not found")
            if name is not None:
                error = _validate_person_name(name, session, person.person_id)
                if error:
                    raise ValidationError(error)
            if custom_threshold is not _UNSET:
                before_value = person.custom_threshold
                person.custom_threshold = None if custom_threshold < 0.0 else custom_threshold
                from facevault.core.event_log_repo import EventLogRepository

                EventLogRepository(session).add_log(
                    "user_correction",
                    "user",
                    "person",
                    person.person_id,
                    {"reason": "person_threshold_update", "old": before_value, "new": person.custom_threshold},
                    before_state={"custom_threshold": before_value},
                    after_state={"custom_threshold": person.custom_threshold},
                )
            if name is not None and name != person.display_name:
                from facevault.config import Config
                from facevault.core.library_paths import rename_person_directory, validate_person_directory_name
                try:
                    output_dir = Config(session).output_dir
                except Exception:
                    output_dir = None
                if output_dir:
                    rename_person_directory(session, person, name, Path(output_dir))
                else:
                    existing_names = [
                        p.display_name for p in session.query(Person).filter(
                            Person.person_id != person.person_id,
                            Person.status != "merged"
                        ).all() if p.display_name
                    ]
                    valid_name = validate_person_directory_name(name, existing_names=existing_names)
                    before = {"display_name": person.display_name}
                    person.display_name = valid_name
                    from facevault.core.event_log_repo import EventLogRepository
                    EventLogRepository(session).add_log(
                        "person_directory_renamed",
                        "user",
                        "person",
                        person.person_id,
                        {"reason": "rename_person_directory", "old": None, "new": valid_name},
                        before_state=before,
                        after_state={"display_name": valid_name},
                    )
            session.commit()
            return {"success": True, "message": "Updated person successfully"}
        except (ValidationError, NotFoundError):
            session.rollback()
            raise
        except ValueError as exc:
            session.rollback()
            raise ValidationError(str(exc)) from exc
        except Exception as exc:
            logger.exception("update_person error: %s", exc)
            session.rollback()
            raise InternalApiError("Internal server error") from exc
        finally:
            session.close()

    def merge_persons(self, source_person_id: int, target_person_id: int, batch_id: str) -> dict:
        session = self._session_factory()
        try:
            from facevault.core.event_log_repo import EventLogRepository
            from facevault.db.models import Subcluster

            source = session.get(Person, source_person_id)
            target = session.get(Person, target_person_id)
            if source is None or target is None:
                raise NotFoundError("One or both persons not found")
            subclusters = session.query(Subcluster).filter_by(person_id=source.person_id).all()
            for subcluster in subclusters:
                subcluster.person_id = target.person_id
            before = {
                "person_id": source.person_id,
                "status": source.status,
                "subcluster_person_ids": {
                    str(subcluster.subcluster_id): source.person_id for subcluster in subclusters
                },
            }
            source.status = "merged"
            event_log = EventLogRepository(session)
            for subcluster in subclusters:
                event_log.add_log(
                    "person_merge_confirmed",
                    "user",
                    "subcluster",
                    subcluster.subcluster_id,
                    {"action": "person_merge_subcluster", "merged_into": target.person_id},
                    before_state={"person_id": source.person_id},
                    after_state={"person_id": target.person_id},
                    batch_id=batch_id or None,
                )
            event_log.add_log(
                "person_merge_confirmed",
                "user",
                "person",
                source.person_id,
                {"merged_into": target.person_id},
                before_state=before,
                after_state={"person_id": source.person_id, "status": "merged"},
                batch_id=batch_id or None,
            )
            try:
                from facevault.config import Config
                from facevault.core.library_paths import merge_person_directory
                output_dir = Config(session).output_dir
                merge_person_directory(session, source, target, output_dir)
            except Exception as e:
                logger.warning(f"Failed to synchronize merge directory on disk: {e}")
            session.commit()
            return {"success": True, "message": "Merged persons successfully"}
        except (NotFoundError, ValidationError):
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise InternalApiError("Internal server error") from exc
        finally:
            session.close()

    def create_person(self, name: str, sample_path: str) -> dict:
        from facevault.core.uow import UnitOfWork

        copied_sample = None
        with UnitOfWork(self._session_factory) as uow:
            try:
                error = _validate_person_name(name, uow.session)
                if error:
                    raise ValidationError(error)
                person = Person(display_name=name, status="active")
                uow.session.add(person)
                uow.session.flush()
                after_state = {
                    "person_id": person.person_id,
                    "display_name": person.display_name,
                    "status": person.status,
                }
                if sample_path:
                    if not to_extended_path(sample_path).is_file():
                        raise ValidationError("Sample path does not exist")
                    source = Path(sample_path)
                    destination_dir = Path.home() / ".facevault" / "samples" / str(person.person_id)
                    to_extended_path(destination_dir).mkdir(parents=True, exist_ok=True)
                    copied_sample = destination_dir / source.name
                    shutil.copy2(str(to_extended_path(source)), str(to_extended_path(copied_sample)))
                    after_state["sample_copied"] = str(copied_sample)
                    cfg = Config(uow.session)
                    face_engine, _ = self._get_engines(cfg.gpu_backend, cfg.gpu_device_id)
                    result = face_engine.analyze_image(str(copied_sample))
                    if result.has_face and result.embedding is not None:
                        from facevault.db.models import Embedding, Face, ModelVersion, Subcluster, SubclusterMember

                        model_version = uow.session.query(ModelVersion).filter_by(
                            model_name="buffalo_l", version_tag="latest"
                        ).first()
                        if model_version is None:
                            model_version = ModelVersion(
                                model_name="buffalo_l",
                                version_tag="latest",
                                dim=512,
                                activated_at=datetime.utcnow(),
                            )
                            uow.session.add(model_version)
                            uow.session.flush()
                        photo = Photo(
                            file_path=str(copied_sample),
                            file_hash=sha256_file(copied_sample),
                            status="active",
                        )
                        uow.session.add(photo)
                        uow.session.flush()
                        embedding = Embedding(
                            vector=result.embedding.astype(np.float32).tobytes(),
                            dim=512,
                        )
                        uow.session.add(embedding)
                        uow.session.flush()
                        face = Face(
                            photo_id=photo.photo_id,
                            bbox_x=float(result.bbox[0]),
                            bbox_y=float(result.bbox[1]),
                            bbox_w=float(result.bbox[2] - result.bbox[0]),
                            bbox_h=float(result.bbox[3] - result.bbox[1]),
                            detection_confidence=float(result.det_score),
                            quality_score=1.0,
                            pose_yaw=0.0,
                            pose_pitch=0.0,
                            embedding_id=embedding.embedding_id,
                            model_version_id=model_version.model_version_id,
                        )
                        uow.session.add(face)
                        uow.session.flush()
                        subcluster = Subcluster(
                            person_id=person.person_id,
                            exemplar_face_ids=json.dumps([face.face_id]),
                            centroid_vector=result.embedding.astype(np.float32).tobytes(),
                            member_count=1,
                            intra_mean=0.0,
                            intra_std=0.0,
                            status="active",
                        )
                        uow.session.add(subcluster)
                        uow.session.flush()
                        person.primary_subcluster_id = subcluster.subcluster_id
                        uow.session.add(SubclusterMember(
                            subcluster_id=subcluster.subcluster_id,
                            face_id=face.face_id,
                            distance_to_nearest_exemplar=0.0,
                            assignment_method="manual",
                        ))
                        after_state["primary_subcluster_id"] = subcluster.subcluster_id
                uow.event_log.add_log(
                    "new_subcluster_created" if sample_path else "auto_assign_face",
                    "user",
                    "person",
                    person.person_id,
                    {"action": "create_person", "name": name},
                    after_state=after_state,
                )
                uow.commit()
                return {"success": True, "message": f"Created person {person.person_id}"}
            except Exception as exc:
                _cleanup_copied_sample(copied_sample)
                if isinstance(exc, (ValidationError, NotFoundError)):
                    raise
                if isinstance(exc, ValueError):
                    raise ValidationError(str(exc)) from exc
                raise InternalApiError("Internal server error") from exc

    def add_sample(self, person_id: int, sample_path: str) -> dict:
        from facevault.core.exemplars import cosine_distance, update_exemplars
        from facevault.core.uow import UnitOfWork
        from facevault.db.models import Embedding, Face, ModelVersion, Subcluster, SubclusterMember

        copied_sample = None
        with UnitOfWork(self._session_factory) as uow:
            try:
                person = uow.session.get(Person, person_id)
                if person is None:
                    raise NotFoundError("Person not found")
                if not sample_path or not to_extended_path(sample_path).is_file():
                    raise ValidationError("Sample path does not exist")
                destination_dir = Path.home() / ".facevault" / "samples" / str(person.person_id)
                to_extended_path(destination_dir).mkdir(parents=True, exist_ok=True)
                copied_sample = destination_dir / Path(sample_path).name
                shutil.copy2(str(to_extended_path(sample_path)), str(to_extended_path(copied_sample)))
                cfg = Config(uow.session)
                face_engine, _ = self._get_engines(cfg.gpu_backend, cfg.gpu_device_id)
                result = face_engine.analyze_image(str(copied_sample))
                if not result.has_face or result.embedding is None:
                    raise ValidationError("No face detected in sample image")
                photo = Photo(file_path=str(copied_sample), file_hash=sha256_file(copied_sample), status="active")
                uow.session.add(photo)
                uow.session.flush()
                model_version = uow.session.query(ModelVersion).filter_by(
                    model_name="buffalo_l", version_tag="latest"
                ).first()
                if model_version is None:
                    model_version = ModelVersion(
                        model_name="buffalo_l",
                        version_tag="latest",
                        dim=512,
                        activated_at=datetime.utcnow(),
                    )
                    uow.session.add(model_version)
                    uow.session.flush()
                embedding = Embedding(vector=result.embedding.astype(np.float32).tobytes(), dim=512)
                uow.session.add(embedding)
                uow.session.flush()
                face = Face(
                    photo_id=photo.photo_id,
                    bbox_x=float(result.bbox[0]),
                    bbox_y=float(result.bbox[1]),
                    bbox_w=float(result.bbox[2] - result.bbox[0]),
                    bbox_h=float(result.bbox[3] - result.bbox[1]),
                    detection_confidence=float(result.det_score),
                    quality_score=1.0,
                    pose_yaw=0.0,
                    pose_pitch=0.0,
                    embedding_id=embedding.embedding_id,
                    model_version_id=model_version.model_version_id,
                )
                uow.session.add(face)
                uow.session.flush()
                before_state = None
                from facevault.core.assignment import assign_face_to_person_subclusters
                cfg = Config(uow.session)
                subcluster = assign_face_to_person_subclusters(
                    uow.session,
                    person,
                    face,
                    result.embedding.astype(np.float32),
                    max_exemplars=cfg.max_exemplars,
                    split_threshold=cfg.subcluster_split_threshold,
                )
                after_state = {
                    "subcluster_id": subcluster.subcluster_id,
                    "exemplar_face_ids": subcluster.exemplar_face_ids,
                    "member_count": subcluster.member_count,
                    "intra_mean": subcluster.intra_mean,
                    "intra_std": subcluster.intra_std,
                }
                uow.event_log.add_log(
                    "exemplar_replaced",
                    "user",
                    "person",
                    person.person_id,
                    {"action": "add_sample", "sample_path": sample_path},
                    before_state=before_state,
                    after_state=after_state,
                )
                uow.commit()
                return {"success": True, "message": f"Added sample to person {person.person_id}"}
            except Exception as exc:
                _cleanup_copied_sample(copied_sample)
                if isinstance(exc, (ValidationError, NotFoundError)):
                    raise
                if isinstance(exc, ValueError):
                    raise ValidationError(str(exc)) from exc
                raise InternalApiError("Internal server error") from exc

    def delete_person(self, person_id: int) -> dict:
        from facevault.core.uow import UnitOfWork
        from facevault.db.models import Subcluster

        with UnitOfWork(self._session_factory) as uow:
            person = uow.session.get(Person, person_id)
            if person is None:
                raise NotFoundError("Person not found")
            before = {
                "person_id": person.person_id,
                "display_name": person.display_name,
                "status": person.status,
            }
            person.status = "deleted"
            subclusters = uow.session.query(Subcluster).filter_by(person_id=person.person_id).all()
            unlinked = []
            for subcluster in subclusters:
                unlinked.append(subcluster.subcluster_id)
                subcluster.person_id = None
            uow.event_log.add_log(
                "face_deleted",
                "user",
                "person",
                person.person_id,
                {"action": "delete_person", "delete_physical_photos": False},
                before_state=before,
                after_state={**before, "status": "deleted", "unlinked_subclusters": unlinked},
            )
            try:
                from facevault.config import Config
                from facevault.core.library_paths import delete_person_directory
                output_dir = Config(uow.session).output_dir
                delete_person_directory(uow.session, person, output_dir)
            except Exception as e:
                logger.warning(f"Failed to synchronize delete directory on disk: {e}")
            try:
                uow.commit()
            except Exception as exc:
                raise InternalApiError("Internal server error") from exc
            return {"success": True, "message": "Deleted person successfully"}

    def get_events(self, filter_actor: str, limit: int, offset: int) -> dict:
        session = self._session_factory()
        try:
            from facevault.db.models import EventLog

            query = session.query(EventLog)
            if filter_actor not in {"all", ""}:
                query = query.filter_by(actor=filter_actor)
            total = query.count()
            logs = query.order_by(EventLog.event_id.desc()).limit(limit).offset(offset).all()
            items = []
            for log in logs:
                before = log.before_state or ""
                after = log.after_state or ""
                reason = log.trigger_reason or ""
                malformed = []
                for label, raw in (("before_state", before), ("after_state", after), ("trigger_reason", reason)):
                    if raw:
                        try:
                            json.loads(raw)
                        except (TypeError, ValueError):
                            malformed.append(label)
                event_type = log.event_type
                if malformed:
                    event_type = "data_error"
                    reason = json.dumps({
                        "data_error": malformed,
                        "raw_trigger_reason": reason,
                        "raw_before_state": before,
                        "raw_after_state": after,
                    }, sort_keys=True)
                items.append({
                    "eventId": log.event_id,
                    "timestamp": log.ts.isoformat() if log.ts else "",
                    "eventType": event_type,
                    "actor": log.actor or "",
                    "targetType": log.target_type,
                    "targetId": log.target_id,
                    "beforeState": before,
                    "afterState": after,
                    "triggerReason": reason,
                    "batchId": log.batch_id or "",
                })
            return {"items": items, "limit": limit, "offset": offset, "total": total}
        finally:
            session.close()

    def undo(self, event_id: int) -> dict:
        session = self._session_factory()
        try:
            from facevault.core.event_log_repo import EventLogRepository
            from facevault.core.undo_service import UndoService

            result = UndoService(session, EventLogRepository(session)).undo_event(event_id)
            if not result.restored and result.status == "not_found":
                raise NotFoundError(result.message)
            session.commit()
            message = json.dumps({
                "event_id": result.event_id,
                "status": result.status,
                "message": result.message,
            }, sort_keys=True)
            return {"success": result.restored, "message": message}
        except NotFoundError:
            session.rollback()
            raise
        except ValueError as exc:
            session.rollback()
            raise ValidationError(str(exc)) from exc
        except Exception as exc:
            session.rollback()
            raise InternalApiError("Internal server error") from exc
        finally:
            session.close()

    def undo_batch(self, batch_id: str) -> dict:
        session = self._session_factory()
        try:
            from facevault.core.event_log_repo import EventLogRepository
            from facevault.core.undo_service import UndoService

            results = UndoService(session, EventLogRepository(session)).undo_batch(batch_id)
            session.commit()
            summary = {
                "batch_id": batch_id,
                "results": [
                    {"event_id": result.event_id, "status": result.status, "message": result.message}
                    for result in results
                ],
            }
            return {
                "success": all(result.restored for result in results),
                "message": json.dumps(summary, sort_keys=True),
            }
        except ValueError as exc:
            session.rollback()
            raise ValidationError(str(exc)) from exc
        except Exception as exc:
            session.rollback()
            raise InternalApiError("Internal server error") from exc
        finally:
            session.close()

    def assign_faces(
        self,
        face_ids: list[int],
        person_id: int,
        subcluster_id: int,
        request_id: str,
    ) -> dict:
        del request_id
        session = self._session_factory()
        try:
            from facevault.db.models import Face, Subcluster, SubclusterMember, Person, Embedding
            from facevault.core.assignment import assign_face_to_person_subclusters

            cfg = Config(session)
            person = session.get(Person, person_id) if person_id else None
            subcluster = session.get(Subcluster, subcluster_id) if subcluster_id else None
            if subcluster is None and person is not None:
                subcluster = session.query(Subcluster).filter_by(person_id=person.person_id, status="active").first()
            if subcluster is None and person is None:
                raise NotFoundError("Target subcluster or person not found")

            assigned = 0
            for face_id in face_ids:
                face = session.get(Face, face_id)
                if face is None:
                    continue
                emb_row = session.get(Embedding, face.embedding_id) if face.embedding_id else None
                if person is not None and emb_row and emb_row.vector:
                    emb_v = np.frombuffer(emb_row.vector, dtype=np.float32)
                    assign_face_to_person_subclusters(
                        session,
                        person,
                        face,
                        emb_v,
                        max_exemplars=cfg.max_exemplars,
                        split_threshold=cfg.subcluster_split_threshold,
                    )
                    assigned += 1
                elif subcluster is not None:
                    exists = session.query(SubclusterMember).filter_by(
                        subcluster_id=subcluster.subcluster_id, face_id=face_id
                    ).first()
                    if exists is None:
                        session.add(SubclusterMember(
                            subcluster_id=subcluster.subcluster_id,
                            face_id=face_id,
                            distance_to_nearest_exemplar=0.0,
                            assignment_method="manual",
                        ))
                        assigned += 1
                        subcluster.member_count = (subcluster.member_count or 0) + 1
            session.commit()
            return {"success": True, "message": f"Assigned {assigned} face(s)"}
        except NotFoundError:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise InternalApiError("Internal server error") from exc
        finally:
            session.close()

    def preview_composite_action(
        self,
        action_type: str,
        source_person_id: int,
        target_person_id: int,
        target_ids: list[int],
        request_id: str,
    ) -> dict:
        del request_id
        session = self._session_factory()
        try:
            from facevault.db.models import Subcluster

            if action_type == "merge_persons":
                source = session.get(Person, source_person_id)
                target = session.get(Person, target_person_id)
                allowed = (
                    source is not None
                    and target is not None
                    and source.person_id != target.person_id
                    and source.status == "active"
                    and target.status == "active"
                )
                subclusters = []
                if source is not None:
                    subclusters = session.query(Subcluster).filter_by(
                        person_id=source.person_id
                    ).order_by(Subcluster.subcluster_id).all()
                items = [{
                    "target_type": "person",
                    "target_id": source_person_id,
                    "before_state": {
                        "person_id": source_person_id,
                        "display_name": source.display_name if source else None,
                        "status": source.status if source else None,
                    },
                    "after_state": {
                        "person_id": source_person_id,
                        "display_name": source.display_name if source else None,
                        "status": "merged",
                    },
                }]
                items.extend({
                    "target_type": "subcluster",
                    "target_id": subcluster.subcluster_id,
                    "before_state": {"person_id": source_person_id},
                    "after_state": {"person_id": target_person_id},
                } for subcluster in subclusters)
                preview = {
                    "action": action_type,
                    "source": source_person_id,
                    "target": target_person_id,
                    "items": items,
                }
            else:
                allowed = False
                preview = {"action": action_type, "target_ids": target_ids}
            return {
                "allowed": allowed,
                "previewJson": json.dumps(preview, sort_keys=True),
                "message": "Ready to apply" if allowed else "Unsupported or invalid action",
            }
        finally:
            session.close()

    def apply_composite_action(
        self,
        action_type: str,
        source_person_id: int,
        target_person_id: int,
        target_ids: list[int],
        request_id: str,
    ) -> dict:
        del target_ids
        if action_type != "merge_persons":
            raise ValidationError("Unsupported composite action")
        return self.merge_persons(source_person_id, target_person_id, request_id)

    def get_folders(self) -> dict:
        session = self._session_factory()
        try:
            cfg = Config(session)
            watched = [value.strip() for value in (cfg.get("watched_folders") or "").split(",") if value.strip()]
            excluded = [value.strip() for value in (cfg.get("exclude_folders") or "").split(",") if value.strip()]
            return {"watchedFolders": watched, "excludeFolders": excluded}
        finally:
            session.close()

    def update_folders(self, watched_folders: list[str], exclude_folders: list[str]) -> dict:
        session = self._session_factory()
        try:
            cfg = Config(session)
            validate_folder_sets(watched_folders, exclude_folders, str(cfg.output_dir))
            cfg.set("watched_folders", validate_setting("watched_folders", ",".join(watched_folders)))
            cfg.set("exclude_folders", validate_setting("exclude_folders", ",".join(exclude_folders)))
            return {"success": True, "message": "Folders updated successfully."}
        except ValueError as exc:
            session.rollback()
            raise ValidationError(str(exc)) from exc
        except Exception as exc:
            session.rollback()
            raise InternalApiError("Internal server error") from exc
        finally:
            session.close()

    def run_gpu_benchmark(self) -> dict:
        session = self._session_factory()
        try:
            cfg = Config(session)
            engine, _ = self._get_engines(cfg.gpu_backend or "directml", cfg.gpu_device_id or 0)
            dummy_image = np.zeros((640, 640, 3), dtype=np.uint8)
            for _ in range(3):
                engine.detect_faces(dummy_image)
            started = time.perf_counter()
            for _ in range(10):
                engine.detect_faces(dummy_image)
                time.sleep(0.05)
            net_time = (time.perf_counter() - started) - 0.5
            iterations_per_second = 1.0 / (net_time / 10.0 if net_time > 0 else 0.001)
            try:
                result = subprocess.run(
                    'powershell.exe -Command "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"',
                    shell=True,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                devices = [line.strip() for line in result.stdout.splitlines() if line.strip()]
                device_name = devices[0] if devices else "Intel Arc A370M GPU"
            except Exception:
                device_name = "Intel Arc A370M GPU"
            providers = []
            try:
                if engine._app and "detection" in engine._app.models:
                    providers = engine._app.models["detection"].session.get_providers()
            except Exception:
                pass
            provider_suffix = f" ({', '.join(providers)})" if providers else ""
            return {
                "deviceName": f"{device_name}{provider_suffix}",
                "iterationsPerSecond": iterations_per_second,
                "backendUsed": engine._active_backend,
            }
        except Exception as exc:
            raise InternalApiError("Internal server error") from exc
        finally:
            session.close()

    def start_scan(self, paths: list[str], force_reprocess: bool = False) -> dict:
        session = self._session_factory()
        try:
            cfg = Config(session)
            output_dir = cfg.output_dir
        finally:
            session.close()

        for raw_path in paths:
            if is_forbidden_path(raw_path, output_dir):
                raise ValidationError(f"Cannot scan forbidden path: {raw_path}")

        with self._operations_lock:
            if self._active_scan_id is not None:
                active_op = self._operations.get(self._active_scan_id)
                if active_op and active_op.get("running"):
                    raise ValidationError("A scan is already running.")
            op_id = str(uuid.uuid4())
            cancel_event = threading.Event()
            record = {
                "id": op_id,
                "kind": "scan",
                "running": True,
                "finished": False,
                "cancelled": False,
                "total": 0,
                "processed": 0,
                "ingested": 0,
                "skipped": 0,
                "moved": 0,
                "copied": 0,
                "unknown": 0,
                "no_face": 0,
                "noFace": 0,
                "errors": 0,
                "currentFile": "",
                "statusMessage": "Discovering files...",
                "fileLogs": [],
            }
            self._operations[op_id] = record
            self._cancel_events[op_id] = cancel_event
            self._active_scan_id = op_id

            worker = threading.Thread(
                target=self._run_scan,
                args=(op_id, paths, force_reprocess, cancel_event),
                name=f"facevault-scan-{op_id}",
                daemon=True,
            )
            self._operation_threads[op_id] = worker
            worker.start()
            return dict(record)

    def _run_scan(
        self,
        op_id: str,
        paths: list[str],
        force_reprocess: bool,
        cancel_event: threading.Event,
    ) -> None:
        from facevault.core.uow import UnitOfWork
        from facevault.core.ingestion_service import IngestionService, IngestDisposition

        processed = ingested = skipped = moved = copied = unknown = no_face = errors = 0
        file_logs: list[str] = []
        total = 0
        try:
            session = self._session_factory()
            try:
                cfg = Config(session)
                exclude_str = cfg.get("exclude_folders") or ""
                configured_excludes = {
                    normalized_path(value.strip())
                    for value in exclude_str.split(",")
                    if value.strip()
                }
                gpu_backend = cfg.gpu_backend
                gpu_device_id = cfg.gpu_device_id
                scan_depth = _parse_scan_depth(cfg.get("scan_depth"))
                output_dir = cfg.output_dir
                if force_reprocess:
                    exclude_paths = list(configured_excludes | {normalized_path(output_dir) / "DoNot_Scan"})
                else:
                    exclude_paths = list(
                        configured_excludes
                        | {normalized_path(p) for p in managed_scan_exclusions(session, output_dir)}
                    )
            finally:
                session.close()

            files_to_ingest = []
            for file_path in _iter_scan_files(
                [Path(path_string) for path_string in paths],
                exclude_paths,
                scan_depth,
                cancel_event,
            ):
                files_to_ingest.append(file_path)
                self._update_operation(
                    op_id,
                    total=len(files_to_ingest),
                    currentFile=file_path.name,
                    statusMessage=f"Discovering files: {len(files_to_ingest)} found",
                )

            if cancel_event.is_set():
                self._update_operation(
                    op_id,
                    running=False,
                    finished=True,
                    cancelled=True,
                    statusMessage="Scan cancelled during discovery.",
                )
                return

            if force_reprocess:
                from facevault.db.models import PhotoLocation
                unique_files: list[Path] = []
                seen_hashes: set[str] = set()
                lookup_session = self._session_factory()
                try:
                    for file_path in files_to_ingest:
                        if cancel_event.is_set():
                            break
                        try:
                            fhash = sha256_file(file_path)
                        except (OSError, IOError):
                            unique_files.append(file_path)
                            continue
                        if fhash in seen_hashes:
                            continue
                        seen_hashes.add(fhash)
                        canonical_loc = (
                            lookup_session.query(PhotoLocation)
                            .filter_by(content_hash=fhash, role="canonical")
                            .first()
                        )
                        if canonical_loc and Path(canonical_loc.path).is_file():
                            unique_files.append(Path(canonical_loc.path))
                        else:
                            unique_files.append(file_path)
                finally:
                    lookup_session.close()

                if cancel_event.is_set():
                    self._update_operation(
                        op_id,
                        running=False,
                        finished=True,
                        cancelled=True,
                        statusMessage="Scan cancelled during discovery.",
                    )
                    return
                files_to_ingest = unique_files

            total = len(files_to_ingest)
            if total == 0:
                self._update_operation(
                    op_id,
                    running=False,
                    finished=True,
                    total=0,
                    statusMessage="No images found.",
                )
                return

            self._update_operation(
                op_id,
                total=total,
                statusMessage=f"Discovered {total} images.",
            )

            logger.info("Scan worker: obtaining engines...")
            face_engine, yolo_engine = self._get_engines(gpu_backend, gpu_device_id)
            logger.info("Scan worker: engines obtained, creating IngestionService...")
            uow = UnitOfWork(self._session_factory)
            service = IngestionService(uow, face_engine=face_engine, yolo_engine=yolo_engine)
            batch_id = uuid.uuid4().hex
            logger.info("Scan worker: starting ingestion of %d files...", len(files_to_ingest))

            for file_path in files_to_ingest:
                file_result = "Error"
                if cancel_event.is_set():
                    self._update_operation(
                        op_id,
                        running=False,
                        finished=True,
                        cancelled=True,
                        total=total,
                        processed=processed,
                        ingested=ingested,
                        skipped=skipped,
                        moved=moved,
                        copied=copied,
                        unknown=unknown,
                        no_face=no_face,
                        noFace=no_face,
                        errors=errors,
                        statusMessage="Scan cancelled.",
                    )
                    return
                try:
                    logger.info("Scan worker: ingesting file %s...", file_path)
                    result = service.ingest_file(
                        str(file_path),
                        batch_id=batch_id,
                        force_reprocess=bool(force_reprocess),
                    )
                    logger.info("Scan worker: ingest_file finished with disposition %s", result.disposition)
                    if result.disposition is IngestDisposition.SKIPPED:
                        skipped += 1
                        file_result = "Skipped"
                    elif result.disposition is IngestDisposition.CORRUPT:
                        errors += 1
                        file_result = "Corrupt"
                    elif result.disposition is IngestDisposition.INGESTED:
                        ingested += 1
                        file_result = "Ingested"
                        if result.photo is not None and result.photo.status == "active":
                            file_result = "Organization error"
                            logger.info("Scan worker: starting photo organization...")
                            move_session = self._session_factory()
                            try:
                                from facevault.db.models import Photo
                                from facevault.core.staging_allocation_service import StagingAllocationService

                                photo = move_session.get(Photo, result.photo.photo_id)
                                if photo is None:
                                    raise ValueError("Ingested photo row is unavailable")
                                allocation_service = StagingAllocationService(move_session, output_dir)
                                allocation = allocation_service.allocate_photo(photo.photo_id)
                                if allocation.primary_destination is None or allocation.error:
                                    move_session.rollback()
                                    allocation_service.rollback_allocations([allocation])
                                    errors += 1
                                else:
                                    try:
                                        move_session.commit()
                                        allocation_service.complete_allocations([allocation])
                                    except Exception:
                                        try:
                                            move_session.rollback()
                                        except Exception:
                                            logger.exception("Failed to rollback organization transaction")
                                        allocation_service.rollback_allocations([allocation])
                                        errors += 1
                                        logger.error("Failed to commit organization")
                                    else:
                                        moved += 1
                                        copied += len(allocation.copied_destinations)
                                        destinations = (allocation.primary_destination, *allocation.copied_destinations)
                                        file_result = ", ".join(dict.fromkeys(path.parent.name for path in destinations))
                                        if allocation.primary_destination and allocation.primary_destination.parent.name == "Unknown":
                                            unknown += 1
                                        elif allocation.primary_destination and allocation.primary_destination.parent.name == "No_Face":
                                            no_face += 1
                            except Exception as exc:
                                move_session.rollback()
                                errors += 1
                                logger.error("Error moving media: %s", type(exc).__name__)
                            finally:
                                move_session.close()
                except Exception as exc:
                    errors += 1
                    logger.error("Error ingesting media: %s", type(exc).__name__)
                    try:
                        uow.rollback()
                    except Exception:
                        pass
                    uow = UnitOfWork(self._session_factory)
                    service = IngestionService(uow, face_engine=face_engine, yolo_engine=yolo_engine)
                finally:
                    processed += 1
                    file_logs.append(f"{file_path.name} → {file_result}")
                    file_logs = file_logs[-200:]
                    if processed % 100 == 0:
                        import gc
                        gc.collect()
                    self._update_operation(
                        op_id,
                        total=total,
                        processed=processed,
                        ingested=ingested,
                        skipped=skipped,
                        moved=moved,
                        copied=copied,
                        unknown=unknown,
                        no_face=no_face,
                        noFace=no_face,
                        errors=errors,
                        currentFile=file_path.name,
                        statusMessage=f"Ingesting file {processed}/{total}",
                        fileLogs=list(file_logs),
                    )

            import gc
            gc.collect()

            self._update_operation(
                op_id,
                running=False,
                finished=True,
                total=total,
                processed=processed,
                ingested=ingested,
                skipped=skipped,
                moved=moved,
                copied=copied,
                unknown=unknown,
                no_face=no_face,
                noFace=no_face,
                errors=errors,
                currentFile="",
                statusMessage=(
                    f"Scan completed: {ingested} ingested, {moved} moved, {copied} copied, "
                    f"{unknown} unknown, {no_face} no face, {skipped} skipped, {errors} errors."
                ),
            )
        except Exception as exc:
            logger.error("Scan operation failed: %s", type(exc).__name__)
            self._update_operation(
                op_id,
                running=False,
                finished=True,
                copied=copied,
                unknown=unknown,
                no_face=no_face,
                noFace=no_face,
                errors=errors + 1 if errors == 0 else errors,
                statusMessage="Scan failed due to an error.",
            )
        finally:
            with self._operations_lock:
                if self._active_scan_id == op_id:
                    self._active_scan_id = None
                if op_id in self._operations:
                    self._operations[op_id]["running"] = False

    def start_refinement(
        self,
        max_candidates: int | None = None,
        request_id: str | None = None,
        since_unix: int | float | None = None,
    ) -> dict:
        op_id = str(uuid.uuid4())
        cancel_event = threading.Event()
        record = {
            "id": op_id,
            "kind": "refinement",
            "running": True,
            "finished": False,
            "cancelled": False,
            "total": 0,
            "processed": 0,
            "ingested": 0,
            "skipped": 0,
            "moved": 0,
            "copied": 0,
            "unknown": 0,
            "no_face": 0,
            "noFace": 0,
            "errors": 0,
            "currentFile": "",
            "statusMessage": "Discovering refinement candidates...",
        }
        with self._operations_lock:
            self._operations[op_id] = record
            self._cancel_events[op_id] = cancel_event

        worker = threading.Thread(
            target=self._run_refinement,
            args=(op_id, max_candidates, request_id, since_unix, cancel_event),
            name=f"facevault-refine-{op_id}",
            daemon=True,
        )
        self._operation_threads[op_id] = worker
        worker.start()
        return dict(record)

    def _run_refinement(
        self,
        op_id: str,
        max_candidates: int | None,
        request_id: str | None,
        since_unix: int | float | None,
        cancel_event: threading.Event,
    ) -> None:
        try:
            if cancel_event.is_set():
                self._update_operation(
                    op_id,
                    running=False,
                    finished=True,
                    cancelled=True,
                    statusMessage="Refinement cancelled.",
                )
                return

            session = self._session_factory()
            try:
                since = None
                if since_unix:
                    since = datetime.fromtimestamp(since_unix, tz=timezone.utc).replace(tzinfo=None)
                effective_max = max_candidates or 5000
                from facevault.db.models import Embedding, Face, ModelVersion
                from facevault.core.refinement_candidates import build_candidate_set
                from facevault.infrastructure.vector_index import VectorIndex

                active_model = (
                    session.query(ModelVersion)
                    .filter(
                        ModelVersion.activated_at.is_not(None),
                        ModelVersion.deprecated_at.is_(None),
                    )
                    .order_by(ModelVersion.model_version_id.desc())
                    .first()
                )
                candidate_ids = build_candidate_set(
                    session,
                    max_batch=min(effective_max, 5000),
                    since=since,
                    vector_index=VectorIndex(session) if active_model else None,
                    model_version_id=active_model.model_version_id if active_model else None,
                )
                embeddings = {}
                candidate_list = list(candidate_ids)
                for i in range(0, len(candidate_list), 500):
                    if cancel_event.is_set():
                        break
                    batch_ids = candidate_list[i:i + 500]
                    rows = (
                        session.query(Face.face_id, Embedding.vector)
                        .join(Embedding, Face.embedding_id == Embedding.embedding_id)
                        .filter(Face.face_id.in_(batch_ids))
                        .all()
                    )
                    for fid, raw_bytes in rows:
                        if raw_bytes:
                            embeddings[fid] = np.frombuffer(raw_bytes, dtype=np.float32)
            finally:
                session.close()

            if cancel_event.is_set():
                self._update_operation(
                    op_id,
                    running=False,
                    finished=True,
                    cancelled=True,
                    statusMessage="Refinement cancelled.",
                )
                return

            total = len(embeddings)
            if total == 0:
                self._update_operation(
                    op_id,
                    running=False,
                    finished=True,
                    total=0,
                    processed=0,
                    statusMessage="No refinement candidates found.",
                )
                return

            self._update_operation(
                op_id,
                total=total,
                processed=0,
                statusMessage=f"Refinement candidates: {total}",
            )
            from facevault.core.refinement_service import RefinementService

            service = RefinementService(self._session_factory)
            job_id = service.run(embeddings, request_id=request_id or None)
            del embeddings
            import gc
            gc.collect()
            self._update_operation(
                op_id,
                running=False,
                finished=True,
                total=total,
                processed=total,
                statusMessage=f"Refinement completed: {job_id}",
            )
        except Exception as exc:
            logger.error("Refinement operation failed: %s", type(exc).__name__)
            self._update_operation(
                op_id,
                running=False,
                finished=True,
                errors=1,
                statusMessage="Refinement failed due to an error.",
            )
        finally:
            with self._operations_lock:
                if op_id in self._operations:
                    self._operations[op_id]["running"] = False

    def get_operation(self, operation_id: str) -> dict:
        with self._operations_lock:
            record = self._operations.get(operation_id)
            if record is None:
                raise NotFoundError("Operation not found")
            return dict(record)

    def cancel_operation(self, operation_id: str) -> dict:
        with self._operations_lock:
            record = self._operations.get(operation_id)
            if record is None:
                raise NotFoundError("Operation not found")
            if not record["running"] or record["finished"]:
                return {"success": False, "message": "Operation is not running."}
            event = self._cancel_events.get(operation_id)
            if event is not None:
                event.set()
            record["cancelled"] = True
            return {"success": True, "message": "Operation cancellation requested."}

    def enroll_person(
        self,
        name: str | None = None,
        sample_paths: list[str] | None = None,
        face_ids: list[int] | None = None,
        person_id: int | None = None,
    ) -> dict:
        from facevault.core.uow import UnitOfWork
        from facevault.core.enrollment_service import EnrollmentService

        sample_paths = sample_paths or []
        face_ids = face_ids or []

        if person_id is None:
            if not name or not name.strip():
                raise ValidationError("Person name is required for new enrollment")
            name = name.strip()
            session = self._session_factory()
            try:
                error = _validate_person_name(name, session)
                if error:
                    raise ValidationError(error)
            finally:
                session.close()
        else:
            session = self._session_factory()
            try:
                person = session.get(Person, person_id)
                if person is None or person.status != "active":
                    raise NotFoundError(f"Person with ID {person_id} not found")
            finally:
                session.close()

        if not sample_paths and not face_ids:
            raise ValidationError("At least one sample path or face ID is required for enrollment")

        uow = UnitOfWork(self._session_factory)
        face_engine = None
        if sample_paths:
            with uow:
                cfg = Config(uow.session)
                backend = cfg.gpu_backend or "directml"
                device_id = cfg.gpu_device_id or 0
            face_engine, _ = self._get_engines(backend, device_id)

        service = EnrollmentService(uow, face_engine=face_engine)
        try:
            res = service.enroll_person(
                name=name or "",
                sample_paths=sample_paths,
                face_ids=face_ids,
                person_id=person_id,
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        except Exception as exc:
            if isinstance(exc, (ValidationError, NotFoundError)):
                raise
            raise InternalApiError("Internal server error") from exc

        enrolled_person_id = res["person_id"]

        op_id = str(uuid.uuid4())
        cancel_event = threading.Event()
        record = {
            "id": op_id,
            "kind": "retroactive_match",
            "personId": enrolled_person_id,
            "running": True,
            "finished": False,
            "cancelled": False,
            "total": 0,
            "processed": 0,
            "errors": 0,
            "autoMergedCount": 0,
            "suggestedCount": 0,
            "statusMessage": "Scanning library for matches...",
        }
        with self._operations_lock:
            self._operations[op_id] = record
            self._cancel_events[op_id] = cancel_event

        worker = threading.Thread(
            target=self._run_retroactive_match,
            args=(op_id, enrolled_person_id, cancel_event),
            name=f"facevault-retro-{op_id}",
            daemon=True,
        )
        self._operation_threads[op_id] = worker
        worker.start()

        return {
            "success": True,
            "personId": res["person_id"],
            "displayName": res["display_name"],
            "samplesEnrolled": res["samples_enrolled"],
            "primarySubclusterId": res["primary_subcluster_id"],
            "retroOperationId": op_id,
        }

    def _run_retroactive_match(
        self,
        op_id: str,
        person_id: int,
        cancel_event: threading.Event,
    ) -> None:
        try:
            if cancel_event.is_set():
                self._update_operation(
                    op_id,
                    running=False,
                    finished=True,
                    cancelled=True,
                    statusMessage="Retroactive match cancelled.",
                )
                return

            from facevault.core.uow import UnitOfWork
            from facevault.core.retroactive_matcher import RetroactiveMatcher

            uow = UnitOfWork(self._session_factory)
            matcher = RetroactiveMatcher(uow)
            results = matcher.match_and_triage(person_id)

            auto_merged = results.get("auto_merged_subclusters", [])
            suggested = results.get("suggested_subclusters", [])
            total_scanned = results.get("total_scanned", 0)

            self._update_operation(
                op_id,
                running=False,
                finished=True,
                total=total_scanned,
                processed=total_scanned,
                autoMergedCount=len(auto_merged),
                suggestedCount=len(suggested),
                statusMessage=(
                    f"Retroactive match complete: {len(auto_merged)} auto-merged, "
                    f"{len(suggested)} suggestions."
                ),
            )
        except Exception as exc:
            logger.error("Retroactive match operation failed: %s", exc)
            self._update_operation(
                op_id,
                running=False,
                finished=True,
                errors=1,
                statusMessage="Retroactive match failed due to an error.",
            )
        finally:
            with self._operations_lock:
                if op_id in self._operations:
                    self._operations[op_id]["running"] = False

    def approve_merge_suggestion(self, staging_id: int) -> dict:
        from facevault.core.uow import UnitOfWork
        from facevault.core.staging_merge_service import StagingMergeService

        with UnitOfWork(self._session_factory) as uow:
            try:
                service = StagingMergeService(uow)
                return service.approve_suggestion(staging_id)
            except ValueError as exc:
                msg = str(exc)
                if "not found" in msg.lower():
                    raise NotFoundError(msg) from exc
                raise ValidationError(msg) from exc
            except Exception as exc:
                if isinstance(exc, (ValidationError, NotFoundError)):
                    raise
                raise InternalApiError("Internal server error") from exc

    def dismiss_merge_suggestion(self, staging_id: int) -> dict:
        from facevault.core.uow import UnitOfWork
        from facevault.core.staging_merge_service import StagingMergeService

        with UnitOfWork(self._session_factory) as uow:
            try:
                service = StagingMergeService(uow)
                return service.dismiss_suggestion(staging_id)
            except ValueError as exc:
                msg = str(exc)
                if "not found" in msg.lower():
                    raise NotFoundError(msg) from exc
                raise ValidationError(msg) from exc
            except Exception as exc:
                if isinstance(exc, (ValidationError, NotFoundError)):
                    raise
                raise InternalApiError("Internal server error") from exc

    def approve_all_merge_suggestions(self) -> dict:
        from facevault.core.uow import UnitOfWork
        from facevault.core.staging_merge_service import StagingMergeService

        with UnitOfWork(self._session_factory) as uow:
            try:
                service = StagingMergeService(uow)
                res = service.approve_all()
                count = res.get("approved_count", 0)
                return {"success": True, "approvedCount": count, "approved_count": count}
            except Exception as exc:
                raise InternalApiError("Internal server error") from exc

    def shutdown(self, wait_timeout: float = 2.0) -> None:
        with self._operations_lock:
            for op_id, event in self._cancel_events.items():
                record = self._operations.get(op_id)
                if record and record.get("running"):
                    event.set()
                    record["cancelled"] = True
            threads = list(self._operation_threads.values())

        deadline = time.time() + wait_timeout
        for thread in threads:
            remaining = max(0.0, deadline - time.time())
            if remaining <= 0:
                break
            if thread.is_alive():
                thread.join(timeout=remaining)
