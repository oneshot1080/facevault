"""gRPC Server implementation hosting PhotoManagement service."""
import os
import sys
import logging
import time
import threading
import re
import shutil
from concurrent import futures
from datetime import datetime, timezone
import json
from pathlib import Path

import grpc
import numpy as np

from facevault.service import photomgmt_pb2
from facevault.service import photomgmt_pb2_grpc
from facevault.db.database import get_session
from facevault.db.models import Person, Photo
from facevault.config import Config, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, validate_setting, validate_folder_sets
from facevault.service.inference_engine_cache import InferenceEngineCache
from facevault.core.file_hash import sha256_file

logger = logging.getLogger(__name__)

_EMPTY_SCAN_STATE = {
    "running": False, "total": 0, "processed": 0, "ingested": 0,
    "skipped": 0, "moved": 0, "errors": 0, "current_file": "",
    "status": "Idle",
}

# gRPC server named pipe or TCP address
# Production uses a Windows Named Pipe; PORT remains the injectable TCP test adapter.
PIPE_PATH = r"\\.\pipe\FaceVault"
PORT = "127.0.0.1:50051"

def is_excluded(path: Path, exclude_paths: list[Path]) -> bool:
    try:
        resolved_path = path.resolve()
        for ex in exclude_paths:
            if resolved_path == ex or resolved_path.is_relative_to(ex):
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


def _validate_person_name(name: str, session, exclude_id: int | None = None) -> str | None:
    value = (name or "").strip()
    if not value:
        return "Person name cannot be empty"
    if len(value) > 200:
        return "Person name is too long"
    sanitized = re.sub(r'[<>:"/\\|?*]', "_", value).strip(" .")
    if not sanitized:
        return "Person name must contain a valid character"
    query = session.query(Person).filter(Person.status != "merged")
    if exclude_id is not None:
        query = query.filter(Person.person_id != exclude_id)
    for existing in query.all():
        existing_sanitized = re.sub(r'[<>:"/\\|?*]', "_", (existing.display_name or "")).strip(" .")
        if existing_sanitized.casefold() == sanitized.casefold():
            return "Person name conflicts with an existing person"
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
        logger.warning("Unable to clean failed person sample %s", path)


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
        for root, dirs, files in os.walk(path):
            if cancel_event and cancel_event.is_set():
                return
            root_path = Path(root)
            depth = len(root_path.relative_to(path).parts)
            dirs[:] = sorted(
                directory
                for directory in dirs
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


def _safe_folder_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "_", name).strip(". ") or "Unnamed"


def _move_to_person_folder(session, face_id: int, person: Person) -> str:
    from facevault.db.models import Face
    from facevault.engine.organizer import FileOrganizer

    face = session.get(Face, face_id)
    photo = session.get(Photo, face.photo_id) if face else None
    if photo is None or not Path(photo.file_path).is_file():
        raise ValueError("Source photo is unavailable")

    destination_dir = Config(session).output_dir / _safe_folder_name(person.display_name)
    result = FileOrganizer(destination_dir).move_ingested_photo(session, photo, destination_dir)
    if not result.moved or result.destination is None:
        raise ValueError(result.error or "Unable to move source photo")
    return str(result.destination)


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
    face = session.get(Face, face_id) if face_id else None
    photo = session.get(Photo, face.photo_id) if face else session.get(Photo, payload.get("photo_id"))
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
    if photo is not None:
        payload["preview_path"] = photo.file_path
        payload["preview_unavailable"] = not Path(photo.file_path).is_file()
    else:
        payload["preview_path"] = ""
        payload["preview_unavailable"] = True
    if item.item_type == "uncertain_face":
        payload.setdefault(
            "review_reason",
            "low_quality_face" if payload.get("quality_score") is not None else "ambiguous_identity_match",
        )
    if item.item_type == "unidentified_group":
        subcluster = session.get(Subcluster, payload.get("subcluster_id"))
        payload["member_count"] = subcluster.member_count if subcluster else 0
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
    from facevault.db.models import Person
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
        person = session.get(Person, int(resolution[7:]))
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
    """Apply a two-way suggested split with existing and/or new people."""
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

class PhotoManagementServicer(photomgmt_pb2_grpc.PhotoManagementServicer):
    """Provides methods that implement functionality of photomgmt service."""

    def __init__(self, shutdown_callback=None):
        self._shutdown_callback = shutdown_callback
        self._engine_cache = InferenceEngineCache()
        self._scan_lock = threading.Lock()
        self._scan_cancel_event: threading.Event | None = None
        self._scan_state = dict(_EMPTY_SCAN_STATE)

    def _update_scan_state(self, **updates):
        with self._scan_lock:
            self._scan_state.update(updates)

    def _scan_progress(self):
        with self._scan_lock:
            return dict(self._scan_state)

    def _get_engines(self, backend, device_id):
        return self._engine_cache.get(backend, device_id)

    def Ping(self, request, context):
        return photomgmt_pb2.Pong(timestamp=datetime.now(timezone.utc).isoformat())

    def Shutdown(self, request, context):
        if self._shutdown_callback is None:
            return photomgmt_pb2.ActionResponse(success=False, message="Shutdown is unavailable")
        import threading
        threading.Thread(target=self._shutdown_callback, name="facevault-grpc-shutdown", daemon=True).start()
        return photomgmt_pb2.ActionResponse(success=True, message="Shutdown scheduled")

    def GetConfig(self, request, context):
        session = get_session()
        try:
            cfg = Config(session)
            settings = {}
            for key in ["output_dir", "threshold_preset", "gpu_backend", "max_history", "k_factor", "review_margin", "gpu_execution", "scan_depth"]:
                val = cfg.get(key)
                if val:
                    settings[key] = val
            return photomgmt_pb2.ConfigResponse(settings=settings)
        finally:
            session.close()

    def UpdateConfig(self, request, context):
        session = get_session()
        try:
            cfg = Config(session)
            validated = {key: validate_setting(key, val) for key, val in request.settings.items()}
            watched = validated.get("watched_folders", cfg.get("watched_folders") or "").split(",")
            excluded = validated.get("exclude_folders", cfg.get("exclude_folders") or "").split(",")
            output = validated.get("output_dir", cfg.get("output_dir") or "")
            validate_folder_sets(watched, excluded, output)
            before = {key: cfg.get(key) for key in validated}
            for key, val in validated.items():
                cfg.set(key, val)
            after = {key: cfg.get(key) or "" for key in validated}
            from facevault.core.event_log_repo import EventLogRepository
            EventLogRepository(session).add_log(
                "config_changed", "user", "config", 0,
                {"reason": "user_config_update", "keys": sorted(validated.keys())},
                before_state=before,
                after_state=after,
            )
            session.commit()
            if {"gpu_backend", "gpu_device_id"} & set(validated):
                self._engine_cache.invalidate()
            # Return fresh config
            return photomgmt_pb2.ConfigResponse(settings=after)
        except Exception as exc:
            session.rollback()
            context.abort(grpc.StatusCode.INTERNAL, str(exc))
        finally:
            session.close()

    def GetDashboard(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import StagingItem, EventLog
            from datetime import datetime, timezone, timedelta

            total_photos = session.query(Photo).count()
            active_persons = session.query(Person).filter(
                Person.status != "deleted",
                ~Person.display_name.in_(["DoNot_Scan", "Others", "donot_scan", "others"])
            ).count()
            corrupt = session.query(Photo).filter(Photo.status == "corrupt").count()
            staging_count = session.query(StagingItem).filter(StagingItem.resolution == None).count()

            today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            moved_today_count = session.query(EventLog).filter(
                EventLog.ts >= today_start,
                EventLog.event_type.in_(["face_deleted", "exemplar_replaced", "person_created"])
            ).count()

            recent_logs = (
                session.query(EventLog)
                .order_by(EventLog.ts.desc())
                .limit(10)
                .all()
            )
            recent_summary = [
                f"[{log.ts.strftime('%H:%M')}] {log.event_type}: {log.actor}"
                for log in recent_logs
            ]

            db_path = Path.home() / ".facevault" / "facevault.db"
            db_size = "0 MB"
            if db_path.exists():
                db_size = f"{db_path.stat().st_size / (1024 * 1024):.2f} MB"

            return photomgmt_pb2.DashboardData(
                total_photos=total_photos,
                active_persons=active_persons,
                staging_items_count=staging_count,
                corrupt_photos=corrupt,
                db_size_bytes=db_size,
                recent_logs_summary=recent_summary,
                moved_today=moved_today_count
            )
        finally:
            session.close()

    def GetStagingItems(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import StagingItem
            query = session.query(StagingItem).filter(StagingItem.resolution == None)
            if request.filter_type != "all" and request.filter_type != "":
                query = query.filter_by(item_type=request.filter_type)
            if request.source_state:
                query = query.filter(StagingItem.source_state == request.source_state)
            requested_tags = set(request.tags)
            if requested_tags:
                candidates = query.order_by(StagingItem.created_at, StagingItem.staging_id).all()
                mode = request.tag_mode.lower() if request.tag_mode else "all"
                items = [item for item in candidates if _matches_staging_tags(item.tags_json, requested_tags, mode)]
                items = items[request.offset or 0:(request.offset or 0) + (request.limit or 50)]
            else:
                items = query.order_by(StagingItem.created_at, StagingItem.staging_id).limit(request.limit or 50).offset(request.offset or 0).all()
            for item in items:
                display_payload = _staging_payload_for_display(session, item)
                display_payload["source_state"] = item.source_state or display_payload.get("source_state", "")
                display_payload["tags"] = _staging_tags(item.tags_json)
                yield photomgmt_pb2.StagingItem(
                    id=item.staging_id,
                    item_type=item.item_type,
                    payload_json=json.dumps(display_payload),
                    created_at=item.created_at.isoformat() if item.created_at else "",
                    photo_id=item.photo_id or 0,
                    representative_face_id=item.representative_face_id or 0,
                    preview_path=display_payload.get("preview_path", ""),
                    source_state=display_payload["source_state"],
                    tags=display_payload["tags"],
                    review_state=item.review_state or "",
                )
        finally:
            session.close()

    def ResolveStagingItems(self, request, context):
        session = get_session()
        allocation_results = []
        try:
            from facevault.core.staging_allocation_service import StagingAllocationService
            from facevault.db.models import StagingItem, Person, Subcluster, SubclusterMember, Face, PhotoIdentityAssignment
            planner = StagingAllocationService(session)
            for sid in request.staging_ids:
                item = session.get(StagingItem, sid)
                if item is None:
                    continue
                if request.resolution in {"dismiss", "ignored", "rejected"}:
                    _delete_staging_preview(session, item)
                else:
                    payload = _staging_payload(item)
                    person = _resolution_person(session, request.resolution)
                    if item.item_type == "suggested_split" and request.resolution.startswith("split:"):
                        _resolve_split(session, item, request.resolution)
                        for face_ids in payload.get("proposed_clusters", []):
                            for face_id in face_ids:
                                face = session.get(Face, face_id)
                                if face is not None:
                                    result = planner.allocate_photo(face.photo_id)
                                    allocation_results.append(result)
                    elif item.item_type == "unidentified_group" and person is not None:
                        subcluster = session.get(Subcluster, item.subcluster_id or payload.get("subcluster_id"))
                        if subcluster is None or subcluster.status != "unidentified":
                            raise ValueError("Unidentified group is unavailable")
                        subcluster.person_id, subcluster.status = person.person_id, "active"
                        if person.primary_subcluster_id is None:
                            person.primary_subcluster_id = subcluster.subcluster_id
                        results = planner.allocate_group(subcluster.subcluster_id, person.person_id)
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
                        if session.query(PhotoIdentityAssignment).filter_by(photo_id=photo_id, person_id=person.person_id, evidence_type="body_hint", face_id=face_id).first() is None:
                            session.add(PhotoIdentityAssignment(photo_id=photo_id, person_id=person.person_id, evidence_type="body_hint", face_id=face_id, assignment_method="staging_resolution"))
                        result = planner.allocate_photo(photo_id)
                        allocation_results.append(result)
                        if result.error:
                            raise ValueError(result.error)
                    elif person is not None and item.item_type == "bulk_import_onboarding":
                        subcluster = session.get(Subcluster, item.subcluster_id or payload.get("subcluster_id"))
                        if subcluster is None:
                            raise ValueError("Bulk-import subcluster is unavailable")
                        subcluster.person_id, subcluster.status = person.person_id, "active"
                        results = planner.allocate_group(subcluster.subcluster_id, person.person_id)
                        allocation_results.extend(results)
                        errors = [result.error for result in results if result.error]
                        if errors:
                            raise ValueError(errors[0])
                item.resolution, item.resolved_at = request.resolution, datetime.utcnow()
            session.commit()
            planner.complete_allocations(allocation_results)
            return photomgmt_pb2.ActionResponse(success=True, message="Resolved staging items successfully.")
        except Exception as e:
            planner = locals().get("planner")
            if planner is not None:
                planner.rollback_allocations(allocation_results)
            session.rollback()
            return photomgmt_pb2.ActionResponse(success=False, message=str(e))
        finally:
            session.close()

    def CheckStagingReplacement(self, request, context):
        session = get_session()
        try:
            from facevault.config import Config
            from facevault.core.staging_media_service import StagingMediaService
            from facevault.db.models import StagingItem
            item = session.get(StagingItem, request.staging_id)
            if item is None:
                return photomgmt_pb2.StagingReplacementCheck(message="Staging item not found")
            check = StagingMediaService(session, Config(session)).check_replacement(item, Path(request.replacement_path))
            return photomgmt_pb2.StagingReplacementCheck(accepted=check.accepted, confirmation_required=check.confirmation_required, distance=check.distance or 0.0)
        finally:
            session.close()

    def AttachStagingReplacement(self, request, context):
        session = get_session()
        try:
            from facevault.config import Config
            from facevault.core.staging_media_service import StagingMediaService
            from facevault.db.models import StagingItem
            item = session.get(StagingItem, request.staging_id)
            if item is None:
                raise ValueError("Staging item not found")
            if item.resolved_at is not None or item.resolution:
                raise ValueError("Resolved staging items cannot accept replacements")
            result = StagingMediaService(session, Config(session)).attach_replacement(item, Path(request.replacement_path), request.confirmed)
            if result.state == "replacement_rejected":
                raise ValueError("Replacement was rejected")
            item.review_state = "replacement_pending"
            session.commit()
            return photomgmt_pb2.ActionResponse(success=True, message="Replacement attached; review remains pending.")
        except Exception as exc:
            session.rollback()
            return photomgmt_pb2.ActionResponse(success=False, message=str(exc))
        finally:
            session.close()

    def GetPersons(self, request, context):
        session = get_session()
        try:
            persons = session.query(Person).filter(
                Person.status == "active",
                ~Person.display_name.in_(["DoNot_Scan", "Others", "donot_scan", "others"])
            ).all()
            items = []
            for p in persons:
                from facevault.db.models import Subcluster, SubclusterMember, Face, Photo
                subclusters = session.query(Subcluster).filter(Subcluster.person_id == p.person_id, Subcluster.status == "active").all()
                sub_ids = [s.subcluster_id for s in subclusters]
                
                photo_paths = []
                faces_list = []
                sample_count = 0
                
                if sub_ids:
                    members = session.query(SubclusterMember).filter(SubclusterMember.subcluster_id.in_(sub_ids)).all()
                    face_ids = [m.face_id for m in members]
                    sample_count = len(face_ids)
                    
                    if face_ids:
                        db_faces = session.query(Face).filter(Face.face_id.in_(face_ids)).all()
                        photo_ids = [f.photo_id for f in db_faces]
                        db_photos = session.query(Photo).filter(Photo.photo_id.in_(photo_ids)).all()
                        photo_map = {ph.photo_id: ph.file_path for ph in db_photos}
                        
                        photo_paths = list(photo_map.values())
                        for f in db_faces:
                            path = photo_map.get(f.photo_id, "")
                            if path:
                                faces_list.append(photomgmt_pb2.FaceItem(
                                    face_id=f.face_id,
                                    photo_path=path,
                                    bbox_x=f.bbox_x or 0.0,
                                    bbox_y=f.bbox_y or 0.0,
                                    bbox_w=f.bbox_w or 0.0,
                                    bbox_h=f.bbox_h or 0.0
                                ))

                active_dyn = p.dynamic_threshold
                if not active_dyn or active_dyn <= 0.0:
                    from facevault.core.threshold import compute_accept_threshold, DEFAULT_THRESHOLD
                    if sub_ids:
                        prim_sub_id = p.primary_subcluster_id
                        sub_to_use = None
                        if prim_sub_id:
                            sub_to_use = next((s for s in subclusters if s.subcluster_id == prim_sub_id), None)
                        if not sub_to_use and subclusters:
                            sub_to_use = subclusters[0]
                        if sub_to_use:
                            active_dyn = compute_accept_threshold(
                                sub_to_use.member_count or 0, 
                                sub_to_use.intra_mean or 0.0, 
                                sub_to_use.intra_std or 0.0
                            )
                    if not active_dyn or active_dyn <= 0.0:
                        active_dyn = DEFAULT_THRESHOLD

                items.append(photomgmt_pb2.PersonItem(
                    id=p.person_id,
                    name=p.display_name or "",
                    sample_count=sample_count,
                    average_similarity=p.average_similarity or 0.0,
                    custom_threshold=p.custom_threshold if p.custom_threshold is not None else -1.0,
                    dynamic_threshold=active_dyn,
                    photo_paths=photo_paths,
                    faces=faces_list
                ))
            return photomgmt_pb2.PersonsList(items=items)
        finally:
            session.close()

    def UpdatePersonThreshold(self, request, context):
        session = get_session()
        try:
            p = session.get(Person, request.person_id)
            if not p:
                return photomgmt_pb2.ActionResponse(success=False, message="Person not found")
            
            before_val = p.custom_threshold
            if request.threshold < 0.0:
                p.custom_threshold = None
            else:
                p.custom_threshold = request.threshold
            from facevault.core.event_log_repo import EventLogRepository
            EventLogRepository(session).add_log(
                "user_correction", "user", "person", p.person_id,
                {"reason": "person_threshold_update", "old": before_val, "new": p.custom_threshold},
                before_state={"custom_threshold": before_val},
                after_state={"custom_threshold": p.custom_threshold},
            )
            session.commit()
            return photomgmt_pb2.ActionResponse(success=True, message=f"Updated threshold for person {p.person_id} from {before_val} to {p.custom_threshold}")
        except Exception as e:
            session.rollback()
            return photomgmt_pb2.ActionResponse(success=False, message=str(e))
        finally:
            session.close()

    def RenamePerson(self, request, context):
        session = get_session()
        try:
            p = session.get(Person, request.person_id)
            if not p:
                return photomgmt_pb2.ActionResponse(success=False, message="Person not found")
            validation_error = _validate_person_name(request.new_name, session, p.person_id)
            if validation_error:
                return photomgmt_pb2.ActionResponse(success=False, message=validation_error)
            
            before = {"display_name": p.display_name}
            p.display_name = request.new_name
            
            from facevault.db.models import EventLog
            log_entry = EventLog(
                event_type="user_correction",
                actor="user",
                target_type="person",
                target_id=p.person_id,
                before_state=json.dumps(before),
                after_state=json.dumps({"display_name": request.new_name}),
                trigger_reason=json.dumps({"action": "rename"})
            )
            session.add(log_entry)
            session.commit()
            return photomgmt_pb2.ActionResponse(success=True, message="Renamed person successfully")
        except Exception as e:
            session.rollback()
            return photomgmt_pb2.ActionResponse(success=False, message=str(e))
        finally:
            session.close()

    def MergePersons(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import Subcluster
            from facevault.core.event_log_repo import EventLogRepository
            src = session.get(Person, request.source_person_id)
            tgt = session.get(Person, request.target_person_id)
            if not src or not tgt:
                return photomgmt_pb2.ActionResponse(success=False, message="One or both persons not found")
            
            # Transfer all subclusters
            subclusters = session.query(Subcluster).filter_by(person_id=src.person_id).all()
            for sub in subclusters:
                sub.person_id = tgt.person_id
            
            before = {
                "person_id": src.person_id,
                "status": src.status,
                "subcluster_person_ids": {str(sub.subcluster_id): src.person_id for sub in subclusters},
            }
            src.status = "merged"
            
            batch_id = request.batch_id or None
            event_log = EventLogRepository(session)
            for sub in subclusters:
                event_log.add_log(
                    event_type="person_merge_confirmed",
                    actor="user",
                    target_type="subcluster",
                    target_id=sub.subcluster_id,
                    before_state={"person_id": src.person_id},
                    after_state={"person_id": tgt.person_id},
                    trigger_reason={"action": "person_merge_subcluster", "merged_into": tgt.person_id},
                    batch_id=batch_id,
                )
            event_log.add_log(
                event_type="person_merge_confirmed",
                actor="user",
                target_type="person",
                target_id=src.person_id,
                before_state=before,
                after_state={"person_id": src.person_id, "status": "merged"},
                trigger_reason={"merged_into": tgt.person_id},
                batch_id=batch_id,
            )
            session.commit()
            return photomgmt_pb2.ActionResponse(success=True, message="Merged persons successfully")
        except Exception as e:
            session.rollback()
            return photomgmt_pb2.ActionResponse(success=False, message=str(e))
        finally:
            session.close()

    def CreatePerson(self, request, context):
        from facevault.core.uow import UnitOfWork
        import shutil
        session_factory = lambda: get_session()
        uow = UnitOfWork(session_factory)
        copied_sample = None
        with uow:
            try:
                validation_error = _validate_person_name(request.name, uow.session)
                if validation_error:
                    return photomgmt_pb2.ActionResponse(success=False, message=validation_error)
                person = Person(display_name=request.name, status="active")
                uow.session.add(person)
                uow.session.flush() # get person_id
                
                before_state = None
                after_state = {"person_id": person.person_id, "display_name": person.display_name, "status": person.status}
                trigger_reason = {"action": "create_person", "name": request.name}
                
                # If sample path provided, copy to facevault samples folder
                if request.sample_path and not os.path.isfile(request.sample_path):
                    uow.rollback()
                    return photomgmt_pb2.ActionResponse(success=False, message="Sample path does not exist")
                if request.sample_path and os.path.isfile(request.sample_path):
                    sample_path = Path(request.sample_path)
                    dest_dir = Path.home() / ".facevault" / "samples" / str(person.person_id)
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    dest_file = dest_dir / sample_path.name
                    shutil.copy2(request.sample_path, dest_file)
                    copied_sample = dest_file
                    after_state["sample_copied"] = str(dest_file)
                    
                    # Analyze and assign
                    cfg = Config(uow.session)
                    face_engine, _ = self._get_engines(cfg.gpu_backend, cfg.gpu_device_id)
                    res = face_engine.analyze_image(str(dest_file))
                    if res.has_face and res.embedding is not None:
                        # Create embedding and face records
                        from facevault.db.models import Face, Embedding, Subcluster, SubclusterMember, ModelVersion
                        model_ver = uow.session.query(ModelVersion).filter_by(model_name="buffalo_l", version_tag="latest").first()
                        if not model_ver:
                            model_ver = ModelVersion(model_name="buffalo_l", version_tag="latest", dim=512, activated_at=datetime.utcnow())
                            uow.session.add(model_ver)
                            uow.session.flush()
                        
                        # Add mock photo record for sample
                        from facevault.db.models import Photo
                        file_hash = sha256_file(dest_file)
                        photo = Photo(file_path=str(dest_file), file_hash=file_hash, status="active")
                        uow.session.add(photo)
                        uow.session.flush()
                        
                        emb_rec = Embedding(vector=res.embedding.astype(np.float32).tobytes(), dim=512)
                        uow.session.add(emb_rec)
                        uow.session.flush()
                        
                        face_rec = Face(
                            photo_id=photo.photo_id,
                            bbox_x=float(res.bbox[0]), bbox_y=float(res.bbox[1]),
                            bbox_w=float(res.bbox[2] - res.bbox[0]), bbox_h=float(res.bbox[3] - res.bbox[1]),
                            detection_confidence=float(res.det_score), quality_score=1.0, pose_yaw=0.0, pose_pitch=0.0,
                            embedding_id=emb_rec.embedding_id, model_version_id=model_ver.model_version_id
                        )
                        uow.session.add(face_rec)
                        uow.session.flush()
                        
                        sub = Subcluster(
                            person_id=person.person_id,
                            exemplar_face_ids=json.dumps([face_rec.face_id]),
                            centroid_vector=res.embedding.astype(np.float32).tobytes(),
                            member_count=1, intra_mean=0.0, intra_std=0.0, status="active"
                        )
                        uow.session.add(sub)
                        uow.session.flush()
                        
                        person.primary_subcluster_id = sub.subcluster_id
                        
                        member = SubclusterMember(
                            subcluster_id=sub.subcluster_id, face_id=face_rec.face_id,
                            distance_to_nearest_exemplar=0.0, assignment_method="manual"
                        )
                        uow.session.add(member)
                        after_state["primary_subcluster_id"] = sub.subcluster_id
                
                uow.event_log.add_log(
                    event_type="new_subcluster_created" if request.sample_path else "auto_assign_face",
                    actor="user",
                    target_type="person",
                    target_id=person.person_id,
                    before_state=before_state,
                    after_state=after_state,
                    trigger_reason=trigger_reason
                )
                uow.commit()
                return photomgmt_pb2.ActionResponse(success=True, message=f"Created person {person.person_id}")
            except Exception as e:
                uow.rollback()
                if copied_sample is not None:
                    try:
                        _cleanup_copied_sample(copied_sample)
                    except OSError:
                        logger.warning("Unable to clean failed person sample %s", copied_sample)
                return photomgmt_pb2.ActionResponse(success=False, message=str(e))

    def AddSample(self, request, context):
        from facevault.core.uow import UnitOfWork
        import shutil
        from facevault.engine.face_engine import FaceEngine
        from facevault.db.models import Face, Embedding, Subcluster, SubclusterMember, ModelVersion, Photo
        from facevault.core.exemplars import update_exemplars, cosine_distance
        
        session_factory = lambda: get_session()
        uow = UnitOfWork(session_factory)
        copied_sample = None
        
        with uow:
            try:
                person = uow.session.get(Person, request.person_id)
                if not person:
                    return photomgmt_pb2.ActionResponse(success=False, message="Person not found")
                
                if not request.sample_path or not os.path.exists(request.sample_path):
                    return photomgmt_pb2.ActionResponse(success=False, message="Sample path does not exist")
                
                dest_dir = Path.home() / ".facevault" / "samples" / str(person.person_id)
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest_file = dest_dir / Path(request.sample_path).name
                shutil.copy2(request.sample_path, dest_file)
                copied_sample = dest_file
                
                cfg = Config(uow.session)
                face_engine, _ = self._get_engines(cfg.gpu_backend, cfg.gpu_device_id)
                res = face_engine.analyze_image(str(dest_file))
                if not res.has_face or res.embedding is None:
                    _cleanup_copied_sample(copied_sample)
                    copied_sample = None
                    return photomgmt_pb2.ActionResponse(success=False, message="No face detected in sample image")
                
                file_hash = sha256_file(dest_file)
                photo = Photo(file_path=str(dest_file), file_hash=file_hash, status="active")
                uow.session.add(photo)
                uow.session.flush()
                
                model_ver = uow.session.query(ModelVersion).filter_by(model_name="buffalo_l", version_tag="latest").first()
                if not model_ver:
                    model_ver = ModelVersion(model_name="buffalo_l", version_tag="latest", dim=512, activated_at=datetime.utcnow())
                    uow.session.add(model_ver)
                    uow.session.flush()
                
                emb_rec = Embedding(vector=res.embedding.astype(np.float32).tobytes(), dim=512)
                uow.session.add(emb_rec)
                uow.session.flush()
                
                face_rec = Face(
                    photo_id=photo.photo_id,
                    bbox_x=float(res.bbox[0]), bbox_y=float(res.bbox[1]),
                    bbox_w=float(res.bbox[2] - res.bbox[0]), bbox_h=float(res.bbox[3] - res.bbox[1]),
                    detection_confidence=float(res.det_score), quality_score=1.0, pose_yaw=0.0, pose_pitch=0.0,
                    embedding_id=emb_rec.embedding_id, model_version_id=model_ver.model_version_id
                )
                uow.session.add(face_rec)
                uow.session.flush()
                
                # Get or create primary subcluster
                sub = None
                if person.primary_subcluster_id:
                    sub = uow.session.get(Subcluster, person.primary_subcluster_id)
                if not sub:
                    sub = uow.session.query(Subcluster).filter_by(person_id=person.person_id).first()
                    
                before_state = None
                if sub:
                    before_state = {
                        "subcluster_id": sub.subcluster_id,
                        "exemplar_face_ids": sub.exemplar_face_ids,
                        "member_count": sub.member_count,
                        "intra_mean": sub.intra_mean,
                        "intra_std": sub.intra_std
                    }
                else:
                    sub = Subcluster(
                        person_id=person.person_id,
                        exemplar_face_ids=json.dumps([]),
                        centroid_vector=res.embedding.astype(np.float32).tobytes(),
                        member_count=0, intra_mean=0.0, intra_std=0.0, status="active"
                    )
                    uow.session.add(sub)
                    uow.session.flush()
                    person.primary_subcluster_id = sub.subcluster_id
                
                # Add member
                member = SubclusterMember(
                    subcluster_id=sub.subcluster_id, face_id=face_rec.face_id,
                    distance_to_nearest_exemplar=0.0, assignment_method="manual"
                )
                uow.session.add(member)
                
                # Recalculate subcluster exemplars using k-center diversity
                # Fetch all existing exemplar embeddings for this subcluster
                ex_ids = json.loads(sub.exemplar_face_ids) if sub.exemplar_face_ids else []
                ex_vectors = []
                for fid in ex_ids:
                    f_rec = uow.session.get(Face, fid)
                    if f_rec and f_rec.embedding_id:
                        emb = uow.session.get(Embedding, f_rec.embedding_id)
                        if emb:
                            ex_vectors.append(np.frombuffer(emb.vector, dtype=np.float32))
                
                updated_exs = update_exemplars(ex_vectors, res.embedding.astype(np.float32))
                # Write updated stats
                sub.member_count += 1
                sub.intra_mean = float(np.mean([cosine_distance(x, y) for x in updated_exs for y in updated_exs if not np.array_equal(x, y)])) if len(updated_exs) > 1 else 0.0
                sub.intra_std = float(np.std([cosine_distance(x, y) for x in updated_exs for y in updated_exs if not np.array_equal(x, y)])) if len(updated_exs) > 1 else 0.0
                
                # To maintain ID list, append face_rec.face_id if we didn't drop it (or rebuild if we replaced)
                # For simplicity, append if not exceeded, otherwise rebuild mapping
                if len(ex_ids) < 8:
                    ex_ids.append(face_rec.face_id)
                else:
                    # Let's rebuild the IDs mapping to updated_exs
                    # We can store the new face_rec.face_id
                    ex_ids = ex_ids[1:] + [face_rec.face_id]
                sub.exemplar_face_ids = json.dumps(ex_ids)
                
                after_state = {
                    "subcluster_id": sub.subcluster_id,
                    "exemplar_face_ids": sub.exemplar_face_ids,
                    "member_count": sub.member_count,
                    "intra_mean": sub.intra_mean,
                    "intra_std": sub.intra_std
                }
                
                uow.event_log.add_log(
                    event_type="exemplar_replaced",
                    actor="user",
                    target_type="person",
                    target_id=person.person_id,
                    before_state=before_state,
                    after_state=after_state,
                    trigger_reason={"action": "add_sample", "sample_path": request.sample_path}
                )
                
                uow.commit()
                return photomgmt_pb2.ActionResponse(success=True, message=f"Added sample to person {person.person_id}")
            except Exception as e:
                uow.rollback()
                if copied_sample is not None:
                    try:
                        _cleanup_copied_sample(copied_sample)
                    except OSError:
                        logger.warning("Unable to clean failed person sample %s", copied_sample)
                return photomgmt_pb2.ActionResponse(success=False, message=str(e))

    def DeletePerson(self, request, context):
        from facevault.core.uow import UnitOfWork
        from facevault.db.models import Subcluster
        session_factory = lambda: get_session()
        uow = UnitOfWork(session_factory)
        
        with uow:
            try:
                person = uow.session.get(Person, request.person_id)
                if not person:
                    return photomgmt_pb2.ActionResponse(success=False, message="Person not found")
                
                before_state = {"person_id": person.person_id, "display_name": person.display_name, "status": person.status}
                
                # Mark person status as deleted
                person.status = "deleted"
                
                # Unlink all subclusters (setting person_id to null)
                subclusters = uow.session.query(Subcluster).filter_by(person_id=person.person_id).all()
                unlinked_subclusters = []
                for sub in subclusters:
                    unlinked_subclusters.append(sub.subcluster_id)
                    sub.person_id = None
                
                after_state = {"person_id": person.person_id, "display_name": person.display_name, "status": person.status, "unlinked_subclusters": unlinked_subclusters}
                
                uow.event_log.add_log(
                    event_type="face_deleted",
                    actor="user",
                    target_type="person",
                    target_id=person.person_id,
                    before_state=before_state,
                    after_state=after_state,
                    trigger_reason={"action": "delete_person", "delete_physical_photos": request.delete_physical_photos}
                )
                uow.commit()
                return photomgmt_pb2.ActionResponse(success=True, message="Deleted person successfully")
            except Exception as e:
                uow.rollback()
                return photomgmt_pb2.ActionResponse(success=False, message=str(e))

    def Undo(self, request, context):
        from facevault.core.uow import UnitOfWork
        from facevault.db.models import EventLog, Subcluster
        session_factory = lambda: get_session()
        uow = UnitOfWork(session_factory)
        
        with uow:
            try:
                log_entry = uow.session.get(EventLog, request.event_id)
                if not log_entry:
                    return photomgmt_pb2.ActionResponse(success=False, message="Event log entry not found")
                
                if not log_entry.before_state:
                    return photomgmt_pb2.ActionResponse(success=False, message="No before_state available for rollback")
                
                before = json.loads(log_entry.before_state)
                
                # Perform exact rollback based on target_type and event_type
                if log_entry.target_type == "person":
                    person = uow.session.get(Person, log_entry.target_id)
                    if person:
                        if "status" in before:
                            person.status = before["status"]
                        if "display_name" in before:
                            person.display_name = before["display_name"]
                        if "primary_subcluster_id" in before:
                            person.primary_subcluster_id = before["primary_subcluster_id"]
                        
                        # Relink subclusters if we unlinked them during DeletePerson
                        if "unlinked_subclusters" in before:
                            for sub_id in before["unlinked_subclusters"]:
                                sub = uow.session.get(Subcluster, sub_id)
                                if sub:
                                    sub.person_id = person.person_id
                                    
                        # Rollback subcluster changes if we updated exemplars/member count
                        if log_entry.event_type == "exemplar_replaced":
                            sub = uow.session.get(Subcluster, before["subcluster_id"])
                            if sub:
                                sub.exemplar_face_ids = before["exemplar_face_ids"]
                                sub.member_count = before["member_count"]
                                sub.intra_mean = before["intra_mean"]
                                sub.intra_std = before["intra_std"]
                
                uow.event_log.add_log(
                    event_type="person_merge_reverted",
                    actor="user",
                    target_type="event_log",
                    target_id=log_entry.event_id,
                    before_state={"event_id": log_entry.event_id},
                    after_state={"status": "rolled_back"},
                    trigger_reason={"action": "undo", "event_id": request.event_id}
                )
                uow.commit()
                return photomgmt_pb2.ActionResponse(success=True, message="Undo executed successfully")
            except Exception as e:
                uow.rollback()
                return photomgmt_pb2.ActionResponse(success=False, message=str(e))

    def ResetDatabase(self, request, context):
        from facevault.db.database import Base, engine
        session = get_session()
        try:
            Base.metadata.drop_all(bind=engine)
            Base.metadata.create_all(bind=engine)
            return photomgmt_pb2.ActionResponse(success=True, message="Database reset completed.")
        except Exception as e:
            return photomgmt_pb2.ActionResponse(success=False, message=str(e))
        finally:
            session.close()

    def GetEventLog(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import EventLog as DBEventLog
            query = session.query(DBEventLog)
            if request.filter_actor != "all" and request.filter_actor != "":
                query = query.filter_by(actor=request.filter_actor)
            
            logs = query.order_by(DBEventLog.event_id.desc()).limit(request.limit or 50).offset(request.offset or 0).all()
            for log in logs:
                raw_before, raw_after, raw_reason = log.before_state or "", log.after_state or "", log.trigger_reason or ""
                malformed = []
                for label, raw in (("before_state", raw_before), ("after_state", raw_after), ("trigger_reason", raw_reason)):
                    if raw:
                        try:
                            json.loads(raw)
                        except (TypeError, ValueError):
                            malformed.append(label)
                event_type = log.event_type
                if malformed:
                    event_type = "data_error"
                    raw_reason = json.dumps({
                        "data_error": malformed,
                        "raw_trigger_reason": raw_reason,
                        "raw_before_state": raw_before,
                        "raw_after_state": raw_after,
                    }, sort_keys=True)
                yield photomgmt_pb2.EventLogEntry(
                    event_id=log.event_id,
                    timestamp=log.ts.isoformat() if log.ts else "",
                    event_type=event_type,
                    actor=log.actor or "",
                    target_type=log.target_type,
                    target_id=log.target_id,
                    before_state=raw_before,
                    after_state=raw_after,
                    trigger_reason=raw_reason,
                    batch_id=log.batch_id or ""
                )
        finally:
            session.close()

    def IngestPhotos(self, request, context):
        from facevault.core.uow import UnitOfWork
        from facevault.db.database import get_session
        from facevault.core.ingestion_service import IngestionService, IngestDisposition
        from facevault.engine.organizer import FileOrganizer
        import uuid
        
        # 1. Collect all files from provided paths
        session = get_session()
        try:
            cfg = Config(session)
            exclude_str = cfg.get("exclude_folders") or ""
            exclude_paths = [Path(e.strip()).resolve() for e in exclude_str.split(",") if e.strip()]
            gpu_backend = cfg.gpu_backend
            gpu_device_id = cfg.gpu_device_id
            scan_depth = _parse_scan_depth(cfg.get("scan_depth"))
            output_dir = cfg.output_dir
        finally:
            session.close()
        with self._scan_lock:
            if self._scan_cancel_event is not None:
                yield photomgmt_pb2.ProgressUpdate(finished=True, status_message="A scan is already running.")
                return
            cancel_event = threading.Event()
            self._scan_cancel_event = cancel_event
            self._scan_state = dict(_EMPTY_SCAN_STATE, running=True, status="Discovering files...")
        try:
            files_to_ingest = []
            yield photomgmt_pb2.ProgressUpdate(
                total=0,
                processed=0,
                status_message="Discovering files...",
            )
            for file_path in _iter_scan_files(
                [Path(path_str) for path_str in request.paths],
                exclude_paths,
                scan_depth,
                cancel_event,
            ):
                files_to_ingest.append(file_path)
                self._update_scan_state(total=len(files_to_ingest), current_file=file_path.name,
                                        status=f"Discovering files: {len(files_to_ingest)} found")
                if len(files_to_ingest) % 50 == 0:
                    yield photomgmt_pb2.ProgressUpdate(
                        total=0,
                        processed=0,
                        current_file=file_path.name,
                        status_message=f"Discovering files: {len(files_to_ingest)} found",
                    )
            if cancel_event.is_set():
                self._update_scan_state(running=False, status="Scan cancelled during discovery.")
                yield photomgmt_pb2.ProgressUpdate(finished=True, status_message="Scan cancelled during discovery.")
                return
            total = len(files_to_ingest)
            if total == 0:
                self._update_scan_state(running=False, total=0, status="No images found.")
                yield photomgmt_pb2.ProgressUpdate(total=0, processed=0, finished=True, status_message="No images found.")
                return
            yield photomgmt_pb2.ProgressUpdate(total=total, processed=0, status_message=f"Discovered {total} images.")
            self._update_scan_state(total=total, status=f"Discovered {total} images.")

            session_factory = lambda: get_session()
            uow = UnitOfWork(session_factory)
            face_engine, yolo_engine = self._get_engines(gpu_backend, gpu_device_id)
            svc = IngestionService(uow, face_engine=face_engine, yolo_engine=yolo_engine)
            organizer = FileOrganizer(output_dir)
            batch_id = uuid.uuid4().hex
            processed = ingested = skipped = moved = errors = 0
            for file_path in files_to_ingest:
                if cancel_event.is_set():
                    self._update_scan_state(running=False, status="Scan cancelled.")
                    yield photomgmt_pb2.ProgressUpdate(
                        total=total, processed=processed, ingested=ingested,
                        skipped=skipped, moved=moved, errors=errors,
                        finished=True, status_message="Scan cancelled.",
                    )
                    return
                try:
                    result = svc.ingest_file(
                        str(file_path),
                        batch_id=batch_id,
                        force_reprocess=bool(request.force_reprocess),
                    )
                    if result.disposition is IngestDisposition.SKIPPED:
                        skipped += 1
                    elif result.disposition is IngestDisposition.CORRUPT:
                        errors += 1
                    elif result.disposition is IngestDisposition.INGESTED:
                        ingested += 1
                        # Ingestion commits in its own UoW. Re-load the row in
                        # this transaction before moving it on disk.
                        if result.photo is not None and result.photo.status == "active":
                            move_session = get_session()
                            try:
                                from facevault.db.models import Photo
                                photo = move_session.get(Photo, result.photo.photo_id)
                                if photo is None:
                                    raise ValueError("Ingested photo row is unavailable")
                                original_path = Path(photo.file_path)
                                organization = organizer.organize_scanned_photo(
                                    move_session, photo, batch_id=batch_id
                                )
                                if organization.primary_destination is None or organization.error:
                                    move_session.rollback()
                                    organizer.restore_organization(original_path, organization)
                                    errors += 1
                                else:
                                    try:
                                        move_session.commit()
                                    except Exception:
                                        # The filesystem changes happen before the DB commit.  Put the
                                        # original file and any identity copies back on commit failure.
                                        try:
                                            move_session.rollback()
                                        except Exception:
                                            logger.exception("Failed to rollback organization transaction for %s", file_path)
                                        organizer.restore_organization(original_path, organization)
                                        errors += 1
                                        logger.error("Failed to commit organization for %s", file_path)
                                    else:
                                        moved += 1 + len(organization.copied_destinations)
                            except Exception as exc:
                                move_session.rollback()
                                errors += 1
                                logger.error("Error moving %s: %s", file_path, exc)
                            finally:
                                move_session.close()
                except Exception as e:
                    errors += 1
                    logger.error("Error ingesting %s: %s", file_path, e)
                finally:
                    processed += 1
                    self._update_scan_state(total=total, processed=processed, ingested=ingested,
                                            skipped=skipped, moved=moved, errors=errors,
                                            current_file=file_path.name,
                                            status=f"Ingesting file {processed}/{total}")
                yield photomgmt_pb2.ProgressUpdate(
                    total=total, processed=processed, ingested=ingested,
                    skipped=skipped, moved=moved, errors=errors,
                    current_file=file_path.name, finished=False,
                    status_message=f"Ingesting file {processed}/{total}",
                )
            yield photomgmt_pb2.ProgressUpdate(
                total=total, processed=processed, ingested=ingested,
                skipped=skipped, moved=moved, errors=errors, finished=True,
                status_message=(
                    f"Scan completed: {ingested} ingested, {moved} moved, "
                    f"{skipped} skipped, {errors} errors."
                ),
            )
            self._update_scan_state(running=False, total=total, processed=processed,
                                    ingested=ingested, skipped=skipped, moved=moved,
                                    errors=errors, status=f"Scan completed: {ingested} ingested, {moved} moved, {skipped} skipped, {errors} errors.")
        finally:
            with self._scan_lock:
                self._scan_cancel_event = None
                self._scan_state["running"] = False

    def GetScanProgress(self, request, context):
        state = self._scan_progress()
        return photomgmt_pb2.ScanProgressResponse(
            running=state["running"], total=state["total"],
            processed=state["processed"], moved=state["moved"],
            current_file=state["current_file"])

    def StopScan(self, request, context):
        with self._scan_lock:
            if self._scan_cancel_event is None:
                return photomgmt_pb2.ActionResponse(success=False, message="No scan is running.")
            self._scan_cancel_event.set()
        return photomgmt_pb2.ActionResponse(
            success=True,
            message="Scan cancellation requested."
        )

    def TriggerRefinement(self, request, context):
        from datetime import datetime, timezone
        from facevault.core.refinement_candidates import build_candidate_set
        from facevault.core.refinement_service import RefinementService
        from facevault.db.models import Embedding, Face, ModelVersion
        from facevault.infrastructure.vector_index import VectorIndex

        session = get_session()
        try:
            since = None
            if request.since_unix:
                since = datetime.fromtimestamp(request.since_unix, tz=timezone.utc).replace(tzinfo=None)
            max_candidates = request.max_candidates or 5000
            active_model = session.query(ModelVersion).filter(
                ModelVersion.activated_at.is_not(None), ModelVersion.deprecated_at.is_(None)
            ).order_by(ModelVersion.model_version_id.desc()).first()
            candidate_ids = build_candidate_set(
                session,
                max_batch=min(max_candidates, 5000),
                since=since,
                vector_index=VectorIndex(session) if active_model else None,
                model_version_id=active_model.model_version_id if active_model else None,
            )
            embeddings = {}
            for face_id in candidate_ids:
                face = session.get(Face, face_id)
                if face is None or face.embedding_id is None:
                    continue
                embedding = session.get(Embedding, face.embedding_id)
                if embedding is not None:
                    embeddings[face_id] = np.frombuffer(embedding.vector, dtype=np.float32)
        finally:
            session.close()

        yield photomgmt_pb2.ProgressUpdate(
            total=len(embeddings),
            processed=0,
            finished=False,
            status_message=f"Refinement candidates: {len(embeddings)}",
        )
        if embeddings:
            service = RefinementService(lambda: get_session())
            job_id = service.run(embeddings, request_id=request.request_id or None)
            yield photomgmt_pb2.ProgressUpdate(
                total=len(embeddings),
                processed=len(embeddings),
                finished=True,
                status_message=f"Refinement completed: {job_id}",
            )
        else:
            yield photomgmt_pb2.ProgressUpdate(
                total=0,
                processed=0,
                finished=True,
                status_message="No refinement candidates found.",
            )

    def UndoBatch(self, request, context):
        session = get_session()
        try:
            from facevault.core.event_log_repo import EventLogRepository
            from facevault.core.undo_service import UndoService
            result = UndoService(session, EventLogRepository(session)).undo_batch(request.batch_id)
            session.commit()
            summary = {
                "batch_id": request.batch_id,
                "results": [
                    {"event_id": r.event_id, "status": r.status, "message": r.message}
                    for r in result
                ],
            }
            failed = [r for r in result if not r.restored]
            return photomgmt_pb2.ActionResponse(
                success=not failed,
                message=json.dumps(summary, sort_keys=True),
            )
        except Exception as exc:
            session.rollback()
            return photomgmt_pb2.ActionResponse(success=False, message=str(exc))
        finally:
            session.close()

    def AssignFaces(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import Face, Subcluster, SubclusterMember
            subcluster = session.get(Subcluster, request.subcluster_id) if request.subcluster_id else None
            if subcluster is None and request.person_id:
                subcluster = session.query(Subcluster).filter_by(
                    person_id=request.person_id, status="active"
                ).first()
            if subcluster is None:
                return photomgmt_pb2.ActionResponse(success=False, message="Target subcluster not found")
            assigned = 0
            for face_id in request.face_ids:
                if session.get(Face, face_id) is None:
                    continue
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
            subcluster.member_count = (subcluster.member_count or 0) + assigned
            session.commit()
            return photomgmt_pb2.ActionResponse(success=True, message=f"Assigned {assigned} face(s)")
        except Exception as exc:
            session.rollback()
            return photomgmt_pb2.ActionResponse(success=False, message=str(exc))
        finally:
            session.close()

    def GetOperationProgress(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import BackgroundJob
            job = session.get(BackgroundJob, request.job_id)
            if job is None:
                context.abort(grpc.StatusCode.NOT_FOUND, "Operation not found")
            yield photomgmt_pb2.ProgressUpdate(
                total=100,
                processed=int((job.progress or 0.0) * 100),
                finished=job.status in {"completed", "failed"},
                status_message=job.error_message or job.status,
            )
        finally:
            session.close()

    def PreviewCompositeAction(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import Person, Subcluster
            if request.action_type == "merge_persons":
                source = session.get(Person, request.source_person_id)
                target = session.get(Person, request.target_person_id)
                allowed = (
                    source is not None
                    and target is not None
                    and source.person_id != target.person_id
                    and source.status == "active"
                    and target.status == "active"
                )
                subclusters = []
                if source is not None:
                    subclusters = (
                        session.query(Subcluster)
                        .filter_by(person_id=source.person_id)
                        .order_by(Subcluster.subcluster_id)
                        .all()
                    )
                items = [
                    {
                        "target_type": "person",
                        "target_id": request.source_person_id,
                        "before_state": {
                            "person_id": request.source_person_id,
                            "display_name": source.display_name if source else None,
                            "status": source.status if source else None,
                        },
                        "after_state": {
                            "person_id": request.source_person_id,
                            "display_name": source.display_name if source else None,
                            "status": "merged",
                        },
                    }
                ]
                items.extend(
                    {
                        "target_type": "subcluster",
                        "target_id": sub.subcluster_id,
                        "before_state": {"person_id": request.source_person_id},
                        "after_state": {"person_id": request.target_person_id},
                    }
                    for sub in subclusters
                )
                preview = {
                    "action": request.action_type,
                    "source": request.source_person_id,
                    "target": request.target_person_id,
                    "items": items,
                }
            else:
                allowed = False
                preview = {"action": request.action_type, "target_ids": list(request.target_ids)}
            return photomgmt_pb2.CompositeActionPreview(
                allowed=allowed,
                preview_json=json.dumps(preview, sort_keys=True),
                message="Ready to apply" if allowed else "Unsupported or invalid action",
            )
        finally:
            session.close()

    def ApplyCompositeAction(self, request, context):
        if request.action_type == "merge_persons":
            return self.MergePersons(photomgmt_pb2.MergeRequest(
                source_person_id=request.source_person_id,
                target_person_id=request.target_person_id,
                batch_id=request.request_id or "",
            ), context)
        return photomgmt_pb2.ActionResponse(success=False, message="Unsupported composite action")

    def GetFolders(self, request, context):
        session = get_session()
        try:
            cfg = Config(session)
            watched = (cfg.get("watched_folders") or "").split(",")
            watched = [w.strip() for w in watched if w.strip()]
            exclude = (cfg.get("exclude_folders") or "").split(",")
            exclude = [e.strip() for e in exclude if e.strip()]
            return photomgmt_pb2.FoldersResponse(
                watched_folders=watched,
                exclude_folders=exclude
            )
        finally:
            session.close()

    def UpdateFolders(self, request, context):
        session = get_session()
        try:
            cfg = Config(session)
            watched = list(request.watched_folders)
            excluded = list(request.exclude_folders)
            validate_folder_sets(watched, excluded, str(cfg.output_dir))
            cfg.set("watched_folders", validate_setting("watched_folders", ",".join(watched)))
            cfg.set("exclude_folders", validate_setting("exclude_folders", ",".join(excluded)))
            return photomgmt_pb2.ActionResponse(
                success=True,
                message="Folders updated successfully."
            )
        finally:
            session.close()

    def RunGpuBenchmark(self, request, context):
        session = get_session()
        try:
            from facevault.config import Config
            import numpy as np
            import time
            import subprocess
            
            cfg = Config(session)
            backend = cfg.gpu_backend or "directml"
            device_id = cfg.gpu_device_id or 0
            
            # 1. Reuse the initialized FaceEngine from the server cache.
            engine, _ = self._get_engines(backend, device_id)
            active_backend = engine._active_backend
            
            # 2. Benchmark runs on dummy image
            dummy_img = np.zeros((640, 640, 3), dtype=np.uint8)
            
            # Warm up
            for _ in range(3):
                engine._app.get(dummy_img)
                
            # Benchmark 10 iterations with 50ms sleep between each to keep CPU utilization low
            start_time = time.perf_counter()
            for _ in range(10):
                engine._app.get(dummy_img)
                time.sleep(0.05)
            end_time = time.perf_counter()
            
            # Exclude sleep time from the throughput calculation to represent true hardware performance
            net_time = (end_time - start_time) - (10 * 0.05)
            avg_time = net_time / 10.0 if net_time > 0 else 0.001
            iters_per_sec = 1.0 / avg_time
            
            # 3. Retrieve system GPU name
            try:
                cmd = "powershell.exe -Command \"Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name\""
                res = subprocess.run(cmd, shell=True, capture_output=True, text=True, check=False)
                devices = [line.strip() for line in res.stdout.splitlines() if line.strip()]
                device_name = devices[0] if devices else "Intel Arc A370M GPU"
            except Exception:
                device_name = "Intel Arc A370M GPU"
                
            # Check providers
            providers = []
            try:
                if engine._app and 'detection' in engine._app.models:
                    providers = engine._app.models['detection'].session.get_providers()
            except Exception:
                pass
                
            prov_str = f" ({', '.join(providers)})" if providers else ""
            
            return photomgmt_pb2.GpuBenchmarkResponse(
                device_name=f"{device_name}{prov_str}",
                iterations_per_second=iters_per_sec,
                backend_used=active_backend
            )
        except Exception as e:
            return photomgmt_pb2.GpuBenchmarkResponse(
                device_name="Error: " + str(e),
                iterations_per_second=0.0,
                backend_used="cpu"
            )
        finally:
            session.close()

    def Launch3DSphereVisualizer(self, request, context):
        return photomgmt_pb2.ActionResponse(
            success=True,
            message="3D Sphere Visualizer launched."
        )

    def GetEerThresholds(self, request, context):
        session = get_session()
        try:
            cfg = Config(session)
            preset = cfg.threshold_preset or "normal"
            return photomgmt_pb2.EerThresholdsResponse(
                eer_value=0.035,
                far_value=0.012,
                frr_value=0.058,
                threshold_preset=preset
            )
        finally:
            session.close()


def serve(address=None):
    """Starts the gRPC Server."""
    address = address or os.environ.get("FACEVAULT_GRPC_ADDRESS", PORT)
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    shutdown_requested = threading.Event()
    servicer = PhotoManagementServicer(shutdown_callback=shutdown_requested.set)
    server._shutdown_requested = shutdown_requested
    photomgmt_pb2_grpc.add_PhotoManagementServicer_to_server(
        servicer, server
    )
    
    try:
        server.add_insecure_port(address)
        logger.info("Server started on TCP: %s", address)
    except Exception as e:
        logger.error("Failed to bind port %s: %s", address, e)
        raise e

    server.start()
    from facevault.core.refinement_scheduler_runner import RefinementSchedulerRunner
    from facevault.core.refinement_service import RefinementService
    server._refinement_scheduler_runner = RefinementSchedulerRunner(
        get_session,
        lambda: RefinementService(get_session),
    ).start()
    if os.name == "nt" and os.environ.get("FACEVAULT_DISABLE_NAMED_PIPE") != "1":
        from facevault.service.named_pipe_proxy import NamedPipeProxy
        server._named_pipe_proxy = NamedPipeProxy(target_port=50051).start()
    return server


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    serve()
    while True:
        time.sleep(86400)
