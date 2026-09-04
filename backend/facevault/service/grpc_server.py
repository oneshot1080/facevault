"""Temporary non-runnable source for Task 3 scan/refinement extraction."""

import logging
import os
from pathlib import Path
import threading

import grpc
import numpy as np

from facevault.config import Config, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from facevault.db.database import get_session
from facevault.service import photomgmt_pb2, photomgmt_pb2_grpc
from facevault.service.inference_engine_cache import InferenceEngineCache


logger = logging.getLogger(__name__)

_EMPTY_SCAN_STATE = {
    "running": False,
    "total": 0,
    "processed": 0,
    "ingested": 0,
    "skipped": 0,
    "moved": 0,
    "errors": 0,
    "current_file": "",
    "status": "Idle",
}


def is_excluded(path: Path, exclude_paths: list[Path]) -> bool:
    try:
        resolved_path = path.resolve()
        for excluded in exclude_paths:
            if resolved_path == excluded or resolved_path.is_relative_to(excluded):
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


class PhotoManagementServicer(photomgmt_pb2_grpc.PhotoManagementServicer):
    """Legacy scan/refinement handlers retained only for Task 3 extraction."""

    def __init__(self):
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

    def IngestPhotos(self, request, context):
        from facevault.core.uow import UnitOfWork
        from facevault.core.ingestion_service import IngestionService, IngestDisposition
        from facevault.engine.organizer import FileOrganizer
        import uuid

        session = get_session()
        try:
            cfg = Config(session)
            exclude_str = cfg.get("exclude_folders") or ""
            exclude_paths = [Path(value.strip()).resolve() for value in exclude_str.split(",") if value.strip()]
            gpu_backend = cfg.gpu_backend
            gpu_device_id = cfg.gpu_device_id
            scan_depth = _parse_scan_depth(cfg.get("scan_depth"))
            output_dir = cfg.output_dir
        finally:
            session.close()
        with self._scan_lock:
            if self._scan_cancel_event is not None:
                yield photomgmt_pb2.ProgressUpdate(
                    finished=True,
                    status_message="A scan is already running.",
                )
                return
            cancel_event = threading.Event()
            self._scan_cancel_event = cancel_event
            self._scan_state = dict(_EMPTY_SCAN_STATE, running=True, status="Discovering files...")
        try:
            files_to_ingest = []
            yield photomgmt_pb2.ProgressUpdate(total=0, processed=0, status_message="Discovering files...")
            for file_path in _iter_scan_files(
                [Path(path_string) for path_string in request.paths],
                exclude_paths,
                scan_depth,
                cancel_event,
            ):
                files_to_ingest.append(file_path)
                self._update_scan_state(
                    total=len(files_to_ingest),
                    current_file=file_path.name,
                    status=f"Discovering files: {len(files_to_ingest)} found",
                )
                if len(files_to_ingest) % 50 == 0:
                    yield photomgmt_pb2.ProgressUpdate(
                        total=0,
                        processed=0,
                        current_file=file_path.name,
                        status_message=f"Discovering files: {len(files_to_ingest)} found",
                    )
            if cancel_event.is_set():
                self._update_scan_state(running=False, status="Scan cancelled during discovery.")
                yield photomgmt_pb2.ProgressUpdate(
                    finished=True,
                    status_message="Scan cancelled during discovery.",
                )
                return
            total = len(files_to_ingest)
            if total == 0:
                self._update_scan_state(running=False, total=0, status="No images found.")
                yield photomgmt_pb2.ProgressUpdate(
                    total=0,
                    processed=0,
                    finished=True,
                    status_message="No images found.",
                )
                return
            yield photomgmt_pb2.ProgressUpdate(
                total=total,
                processed=0,
                status_message=f"Discovered {total} images.",
            )
            self._update_scan_state(total=total, status=f"Discovered {total} images.")

            uow = UnitOfWork(lambda: get_session())
            face_engine, yolo_engine = self._get_engines(gpu_backend, gpu_device_id)
            service = IngestionService(uow, face_engine=face_engine, yolo_engine=yolo_engine)
            organizer = FileOrganizer(output_dir)
            batch_id = uuid.uuid4().hex
            processed = ingested = skipped = moved = errors = 0
            for file_path in files_to_ingest:
                if cancel_event.is_set():
                    self._update_scan_state(running=False, status="Scan cancelled.")
                    yield photomgmt_pb2.ProgressUpdate(
                        total=total,
                        processed=processed,
                        ingested=ingested,
                        skipped=skipped,
                        moved=moved,
                        errors=errors,
                        finished=True,
                        status_message="Scan cancelled.",
                    )
                    return
                try:
                    result = service.ingest_file(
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
                        if result.photo is not None and result.photo.status == "active":
                            move_session = get_session()
                            try:
                                from facevault.db.models import Photo

                                photo = move_session.get(Photo, result.photo.photo_id)
                                if photo is None:
                                    raise ValueError("Ingested photo row is unavailable")
                                original_path = Path(photo.file_path)
                                organization = organizer.organize_scanned_photo(
                                    move_session,
                                    photo,
                                    batch_id=batch_id,
                                )
                                if organization.primary_destination is None or organization.error:
                                    move_session.rollback()
                                    organizer.restore_organization(original_path, organization)
                                    errors += 1
                                else:
                                    try:
                                        move_session.commit()
                                    except Exception:
                                        try:
                                            move_session.rollback()
                                        except Exception:
                                            logger.exception("Failed to rollback organization transaction")
                                        organizer.restore_organization(original_path, organization)
                                        errors += 1
                                        logger.error("Failed to commit organization")
                                    else:
                                        moved += 1 + len(organization.copied_destinations)
                            except Exception as exc:
                                move_session.rollback()
                                errors += 1
                                logger.error("Error moving media: %s", type(exc).__name__)
                            finally:
                                move_session.close()
                except Exception as exc:
                    errors += 1
                    logger.error("Error ingesting media: %s", type(exc).__name__)
                finally:
                    processed += 1
                    self._update_scan_state(
                        total=total,
                        processed=processed,
                        ingested=ingested,
                        skipped=skipped,
                        moved=moved,
                        errors=errors,
                        current_file=file_path.name,
                        status=f"Ingesting file {processed}/{total}",
                    )
                yield photomgmt_pb2.ProgressUpdate(
                    total=total,
                    processed=processed,
                    ingested=ingested,
                    skipped=skipped,
                    moved=moved,
                    errors=errors,
                    current_file=file_path.name,
                    finished=False,
                    status_message=f"Ingesting file {processed}/{total}",
                )
            yield photomgmt_pb2.ProgressUpdate(
                total=total,
                processed=processed,
                ingested=ingested,
                skipped=skipped,
                moved=moved,
                errors=errors,
                finished=True,
                status_message=(
                    f"Scan completed: {ingested} ingested, {moved} moved, "
                    f"{skipped} skipped, {errors} errors."
                ),
            )
            self._update_scan_state(
                running=False,
                total=total,
                processed=processed,
                ingested=ingested,
                skipped=skipped,
                moved=moved,
                errors=errors,
                status=(
                    f"Scan completed: {ingested} ingested, {moved} moved, "
                    f"{skipped} skipped, {errors} errors."
                ),
            )
        finally:
            with self._scan_lock:
                self._scan_cancel_event = None
                self._scan_state["running"] = False

    def GetScanProgress(self, request, context):
        state = self._scan_progress()
        return photomgmt_pb2.ScanProgressResponse(
            running=state["running"],
            total=state["total"],
            processed=state["processed"],
            moved=state["moved"],
            current_file=state["current_file"],
        )

    def StopScan(self, request, context):
        with self._scan_lock:
            if self._scan_cancel_event is None:
                return photomgmt_pb2.ActionResponse(success=False, message="No scan is running.")
            self._scan_cancel_event.set()
        return photomgmt_pb2.ActionResponse(success=True, message="Scan cancellation requested.")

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
                ModelVersion.activated_at.is_not(None),
                ModelVersion.deprecated_at.is_(None),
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
