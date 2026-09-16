import json
from datetime import datetime
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Optional
import cv2
import numpy as np

from facevault.core.uow import UnitOfWork
from facevault.db.models import Photo, Face, Body, Embedding, StagingItem, ModelVersion
from facevault.engine.face_engine import FaceEngine
from facevault.engine.yolo_engine import YoloEngine
from facevault.core.quality import calculate_quality_score
from facevault.core.linker import link_faces_to_bodies, suppress_overlapping_faces
from facevault.core.loader import load_active_subclusters_with_exemplars
from facevault.core.assignment import assign_face_to_subclusters
from facevault.core.rescan_service import remove_existing_photo, rebuild_subclusters, remap_staging_references
from facevault.config import VIDEO_EXTENSIONS
from facevault.core.file_hash import sha256_file
from facevault.core.library_paths import to_extended_path


class IngestDisposition(str, Enum):
    INGESTED = "ingested"
    SKIPPED = "skipped"
    CORRUPT = "corrupt"


@dataclass(frozen=True)
class IngestResult:
    photo: Optional[Photo]
    disposition: IngestDisposition
    reason: str


def _imread_unicode(file_path: str) -> Optional[np.ndarray]:
    """Read image supporting Unicode/non-ASCII, long file paths, and HEIC/HEIF on Windows."""
    p = Path(file_path)
    if p.suffix.lower() in {".heic", ".heif"}:
        try:
            from PIL import Image
            import pillow_heif
            pillow_heif.register_heif_opener()
            pil_img = Image.open(str(to_extended_path(file_path)))
            rgb = np.array(pil_img.convert("RGB"))
            return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        except Exception:
            return None
    try:
        data = np.fromfile(str(to_extended_path(file_path)), dtype=np.uint8)
        if data.size == 0:
            return None
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        del data
        return img
    except Exception:
        return None


class IngestionService:
    DETECT_CONF_MIN = 0.5
    QUALITY_MIN = 0.3
    def __init__(
        self,
        uow: UnitOfWork,
        face_engine: Optional[FaceEngine] = None,
        yolo_engine: Optional[YoloEngine] = None
    ):
        self.uow = uow
        self.face_engine = face_engine
        self.yolo_engine = yolo_engine

        # Check and load ML models if needed
        if self.face_engine is not None and hasattr(self.face_engine, "initialize") and getattr(self.face_engine, "_app", None) is None:
            self.face_engine.initialize()
        if self.yolo_engine is not None and hasattr(self.yolo_engine, "initialize") and getattr(self.yolo_engine, "model", None) is None:
            self.yolo_engine.initialize()

    def _hash_file(self, file_path: str) -> str:
        return sha256_file(file_path)

    def _current_model_version(self, dim: int) -> ModelVersion:
        model_ver = self.uow.session.query(ModelVersion).filter_by(
            model_name="buffalo_l", version_tag=FaceEngine.MODEL_VERSION_TAG
        ).first()
        if model_ver:
            return model_ver

        now = datetime.utcnow()
        self.uow.session.query(ModelVersion).filter(
            ModelVersion.model_name == "buffalo_l",
            ModelVersion.deprecated_at.is_(None),
        ).update({ModelVersion.deprecated_at: now}, synchronize_session=False)
        model_ver = ModelVersion(
            model_name="buffalo_l",
            version_tag=FaceEngine.MODEL_VERSION_TAG,
            dim=dim,
            activated_at=now,
        )
        self.uow.session.add(model_ver)
        self.uow.session.flush()
        return model_ver

    def _ingest_video(self, file_path: str, batch_id: str = None, force_reprocess: bool = False) -> IngestResult:
        if not force_reprocess:
            with self.uow:
                existing = self.uow.session.query(Photo).filter_by(file_path=file_path).first()
                if existing:
                    return IngestResult(None, IngestDisposition.SKIPPED, "existing_path")

        try:
            file_hash = self._hash_file(file_path)
        except (OSError, IOError) as exc:
            return IngestResult(None, IngestDisposition.CORRUPT, f"source_unavailable: {exc}")
        with self.uow:
            removal = remove_existing_photo(self.uow.session, file_path, file_hash) if force_reprocess else None
            rebuilt_ids = rebuild_subclusters(self.uow.session, removal.affected_subcluster_ids) if removal else set()
            existing = self.uow.session.query(Photo).filter_by(file_hash=file_hash).first()
            if existing and not force_reprocess:
                if not Path(existing.file_path).is_file() and Path(file_path).is_file():
                    existing.file_path = file_path
                    self.uow.commit()
                    self.uow.session.refresh(existing)
                    self.uow.session.expunge(existing)
                    return IngestResult(existing, IngestDisposition.INGESTED, "rebound_missing_path")
                return IngestResult(None, IngestDisposition.SKIPPED, "existing_hash")

            results = []
            has_error = False
            error_msg = None
            if self.face_engine:
                if hasattr(self.face_engine, "analyze_video_faces"):
                    results = self.face_engine.analyze_video_faces(Path(file_path))
                elif hasattr(self.face_engine, "analyze_video"):
                    single = self.face_engine.analyze_video(Path(file_path))
                    results = [single] if single else []

            if results and len(results) == 1 and results[0].error:
                has_error = True
                error_msg = results[0].error

            if force_reprocess and (not results or has_error):
                self.uow.rollback()
                return IngestResult(None, IngestDisposition.CORRUPT, "decoder_failed_preserved_existing")
            if removal is not None:
                photo = self.uow.session.get(Photo, removal.photo_id)
                photo.file_path = file_path
                photo.file_hash = file_hash
                photo.import_batch_id = batch_id
                photo.status = "active" if not has_error else "corrupt"
            else:
                photo = Photo(
                    file_path=file_path,
                    file_hash=file_hash,
                    import_batch_id=batch_id,
                    status="active" if not has_error else "corrupt",
                )
                self.uow.session.add(photo)
            self.uow.session.flush()

            valid_results = [r for r in results if r and r.has_face and r.embedding is not None]

            if not valid_results:
                if removal is not None:
                    remap_staging_references(self.uow.session, removal, photo.photo_id)
                self.uow.event_log.add_log(
                    event_type="photo_force_rescanned" if force_reprocess else "video_ingested",
                    actor="system",
                    target_type="photo",
                    target_id=photo.photo_id,
                    trigger_reason={"reason": "video_frame_sampling", "file_path": file_path},
                    after_state={"faces_detected": 0, "error": error_msg,
                                 "old_photo_id": removal.photo_id if removal else None,
                                 "replacement_photo_id": photo.photo_id if force_reprocess else None,
                                 "rebuilt_subcluster_ids": []},
                    batch_id=batch_id,
                )
                self.uow.commit()
                self.uow.session.refresh(photo)
                self.uow.session.expunge(photo)
                if has_error:
                    return IngestResult(photo, IngestDisposition.CORRUPT, "decoder_failed")
                return IngestResult(photo, IngestDisposition.INGESTED, "new_file")

            for result in valid_results:
                model_ver = self._current_model_version(len(result.embedding))

                vector = result.embedding.astype(np.float32)
                embedding = Embedding(
                    vector=vector.tobytes(),
                    dim=len(vector),
                    model_version_id=model_ver.model_version_id,
                )
                self.uow.session.add(embedding)
                self.uow.session.flush()
                x1, y1, x2, y2 = result.bbox or (0, 0, 0, 0)
                face = Face(
                    photo_id=photo.photo_id,
                    bbox_x=float(x1),
                    bbox_y=float(y1),
                    bbox_w=float(x2 - x1),
                    bbox_h=float(y2 - y1),
                    detection_confidence=float(result.det_score),
                    quality_score=float(result.quality_score) if getattr(result, "quality_score", 0.0) > 0.0 else 1.0,
                    pose_yaw=result.pose_yaw,
                    pose_pitch=result.pose_pitch,
                    embedding_id=embedding.embedding_id,
                    model_version_id=model_ver.model_version_id,
                )
                self.uow.session.add(face)
                self.uow.session.flush()

                assignment = assign_face_to_subclusters(
                    self.uow,
                    face_id=face.face_id,
                    embedding=vector,
                    subclusters_with_exemplars=load_active_subclusters_with_exemplars(
                        self.uow.session, model_ver.model_version_id
                    ),
                )
                if removal is not None:
                    remap_staging_references(
                        self.uow.session,
                        removal,
                        photo.photo_id,
                        face.face_id,
                        assignment.subcluster_id,
                    )
            rebuilt_ids |= rebuild_subclusters(self.uow.session, removal.affected_subcluster_ids) if removal else set()
            self.uow.event_log.add_log(
                event_type="photo_force_rescanned" if force_reprocess else "video_ingested",
                actor="system",
                target_type="photo",
                target_id=photo.photo_id,
                trigger_reason={"reason": "video_frame_sampling", "file_path": file_path},
                after_state={"faces_detected": len(valid_results), "sample_count": sum(r.face_count for r in valid_results),
                             "old_photo_id": removal.photo_id if removal else None,
                             "replacement_photo_id": photo.photo_id if force_reprocess else None,
                             "rebuilt_subcluster_ids": sorted(rebuilt_ids)},
                batch_id=batch_id,
            )
            self.uow.commit()
            self.uow.session.refresh(photo)
            self.uow.session.expunge(photo)
            return IngestResult(photo, IngestDisposition.INGESTED, "new_file")

    def ingest_file(self, file_path: str, batch_id: str = None, force_reprocess: bool = False) -> IngestResult:
        if Path(file_path).suffix.lower() in VIDEO_EXTENSIONS:
            return self._ingest_video(file_path, batch_id, force_reprocess)
        if not force_reprocess:
            with self.uow:
                existing = self.uow.session.query(Photo).filter_by(file_path=file_path).first()
                if existing:
                    return IngestResult(None, IngestDisposition.SKIPPED, "existing_path")

        try:
            file_hash = self._hash_file(file_path)
        except (OSError, IOError) as exc:
            return IngestResult(None, IngestDisposition.CORRUPT, f"source_unavailable: {exc}")
        
        with self.uow:
            removal = remove_existing_photo(self.uow.session, file_path, file_hash) if force_reprocess else None
            rebuilt_ids = rebuild_subclusters(self.uow.session, removal.affected_subcluster_ids) if removal else set()
            # Check for duplicate
            existing = self.uow.session.query(Photo).filter_by(file_hash=file_hash).first()
            if existing and not force_reprocess:
                if not Path(existing.file_path).is_file() and Path(file_path).is_file():
                    existing.file_path = file_path
                    self.uow.commit()
                    return IngestResult(existing, IngestDisposition.INGESTED, "rebound_missing_path")
                return IngestResult(None, IngestDisposition.SKIPPED, "existing_hash")

            image = _imread_unicode(file_path)
            if image is None:
                if removal is not None:
                    self.uow.rollback()
                    return IngestResult(None, IngestDisposition.CORRUPT, "decoder_failed_preserved_existing")
                photo = Photo(
                    file_path=file_path,
                    file_hash=file_hash,
                    import_batch_id=batch_id,
                    status="corrupt"
                )
                self.uow.session.add(photo)
                self.uow.commit()
                self.uow.session.refresh(photo)
                self.uow.session.expunge(photo)
                return IngestResult(photo, IngestDisposition.CORRUPT, "decoder_failed")

            h, w = image.shape[:2]
            if removal is not None:
                photo = self.uow.session.get(Photo, removal.photo_id)
                photo.file_path = file_path
                photo.file_hash = file_hash
                photo.import_batch_id = batch_id
                photo.status = "active"
                photo.width = w
                photo.height = h
            else:
                photo = Photo(
                    file_path=file_path,
                    file_hash=file_hash,
                    import_batch_id=batch_id,
                    status="active",
                    width=w,
                    height=h,
                )
                self.uow.session.add(photo)
            self.uow.session.flush()

            # Run Face detection
            detected_faces = []
            if self.face_engine:
                detected_faces = self.face_engine.detect_faces(image)

            detected_faces, overlapping_faces = suppress_overlapping_faces(detected_faces)
            for discarded in overlapping_faces:
                self.uow.event_log.add_log(
                    event_type="face_discarded_overlap",
                    actor="system",
                    target_type="photo",
                    target_id=photo.photo_id,
                    trigger_reason={
                        "reason": "face_bbox_iou_above_limit",
                        "iou_limit": 0.6,
                        "detection_confidence": float(discarded.det_score),
                    },
                )

            # Get or create active ModelVersion for ArcFace embeddings
            model_ver_id = None
            if detected_faces:
                model_ver = self._current_model_version(512)
                model_ver_id = model_ver.model_version_id

            # Save faces and embeddings
            face_records = []
            accepted_faces: list[tuple[Face, Any]] = []
            for f in detected_faces:
                if float(f.det_score) < self.DETECT_CONF_MIN:
                    self.uow.event_log.add_log(
                        event_type="face_discarded_detection",
                        actor="system",
                        target_type="photo",
                        target_id=photo.photo_id,
                        trigger_reason={
                            "reason": "detection_confidence_below_minimum",
                            "detection_confidence": float(f.det_score),
                            "detect_conf_min": self.DETECT_CONF_MIN,
                        },
                    )
                    continue
                x1, y1, x2, y2 = f.bbox
                bbox_w = x2 - x1
                bbox_h = y2 - y1

                pitch_val = None
                yaw_val = None
                pose_tuple = None
                if hasattr(f, 'pose') and f.pose is not None and len(f.pose) >= 2:
                    pitch_val = float(f.pose[0])
                    yaw_val = float(f.pose[1])
                    pose_tuple = (yaw_val, pitch_val)

                quality_score = calculate_quality_score(image, f.bbox, pose_tuple)

                embedding_id = None
                # Filter low-quality faces (<0.3 score) -> stage in staging_items as 'uncertain_face' without embedding
                if quality_score >= self.QUALITY_MIN:
                    if hasattr(f, 'embedding') and f.embedding is not None:
                        vector_blob = f.embedding.astype(np.float32).tobytes()
                        embedding_record = Embedding(
                            vector=vector_blob,
                            dim=len(f.embedding),
                            model_version_id=model_ver_id,
                        )
                        self.uow.session.add(embedding_record)
                        self.uow.session.flush()
                        embedding_id = embedding_record.embedding_id

                face_record = Face(
                    photo_id=photo.photo_id,
                    bbox_x=float(x1),
                    bbox_y=float(y1),
                    bbox_w=float(bbox_w),
                    bbox_h=float(bbox_h),
                    detection_confidence=float(f.det_score),
                    quality_score=float(quality_score),
                    pose_yaw=yaw_val,
                    pose_pitch=pitch_val,
                    embedding_id=embedding_id,
                    model_version_id=model_ver_id if embedding_id else None
                )
                self.uow.session.add(face_record)
                self.uow.session.flush()
                face_records.append(face_record)
                accepted_faces.append((face_record, f))

                if quality_score < self.QUALITY_MIN:
                    staging_item = StagingItem(
                        item_type="uncertain_face",
                        payload_json=json.dumps({
                            "face_id": face_record.face_id,
                            "photo_id": photo.photo_id,
                            "bbox": [float(x1), float(y1), float(x2), float(y2)],
                            "detection_confidence": float(f.det_score),
                            "quality_score": float(quality_score),
                            "pose_yaw": yaw_val,
                            "pose_pitch": pitch_val
                        })
                    )
                    self.uow.session.add(staging_item)

            # Run Body detection
            detected_bodies = []
            if self.yolo_engine:
                if hasattr(self.yolo_engine, "detect_bodies"):
                    detected_bodies = self.yolo_engine.detect_bodies(image)
            del image

            # Save bodies
            body_records = []
            bodies_for_linker = []
            for b in detected_bodies:
                bx1, by1, bx2, by2, bconf = b
                bw = bx2 - bx1
                bh = by2 - by1
                
                body_record = Body(
                    photo_id=photo.photo_id,
                    bbox_x=float(bx1),
                    bbox_y=float(by1),
                    bbox_w=float(bw),
                    bbox_h=float(bh),
                    detection_confidence=float(bconf)
                )
                self.uow.session.add(body_record)
                self.uow.session.flush()
                body_records.append(body_record)
                
                bodies_for_linker.append({
                    "id": body_record.body_id,
                    "bbox": (bx1, by1, bx2, by2)
                })

            # Link bodies to faces based on IoU
            if face_records and bodies_for_linker:
                faces_for_linker = []
                for face_record, f in accepted_faces:
                    faces_for_linker.append({
                        "id": face_record.face_id,
                        "bbox": tuple(f.bbox)
                    })
                
                links = link_faces_to_bodies(faces_for_linker, bodies_for_linker, threshold=0.3)
                for face_id, body_id in links.items():
                    for br in body_records:
                        if br.body_id == body_id:
                            br.linked_face_id = face_id

            # Load active subclusters and exemplar vectors
            active_subs = load_active_subclusters_with_exemplars(self.uow.session, model_ver_id)

            # Loop through face records to assign high-quality faces
            assignments = []
            for face_record, f in accepted_faces:
                if face_record.embedding_id is not None:
                    assignment = assign_face_to_subclusters(
                        self.uow,
                        face_id=face_record.face_id,
                        embedding=f.embedding.astype(np.float32),
                        subclusters_with_exemplars=active_subs
                    )
                    assignments.append((face_record, assignment))

            if removal is not None:
                replacement_face = replacement_assignment = None
                if len(assignments) == 1:
                    replacement_face, replacement_assignment = assignments[0]
                remap_staging_references(
                    self.uow.session,
                    removal,
                    photo.photo_id,
                    replacement_face.face_id if replacement_face else None,
                    replacement_assignment.subcluster_id if replacement_assignment else None,
                )

            rebuilt_ids |= rebuild_subclusters(self.uow.session, removal.affected_subcluster_ids) if removal else set()
            # Log events into event_log
            self.uow.event_log.add_log(
                event_type="photo_force_rescanned" if force_reprocess else "photo_ingested",
                actor="system",
                target_type="photo",
                target_id=photo.photo_id,
                trigger_reason={"reason": "manual_import", "file_path": file_path},
                after_state={
                    "file_hash": file_hash,
                    "faces_detected": len(detected_faces),
                    "bodies_detected": len(detected_bodies),
                    "old_photo_id": removal.photo_id if removal else None,
                    "replacement_photo_id": photo.photo_id if force_reprocess else None,
                    "rebuilt_subcluster_ids": sorted(rebuilt_ids),
                },
                batch_id=batch_id
            )

            self.uow.commit()
            self.uow.session.refresh(photo)
            self.uow.session.expunge(photo)
            return IngestResult(photo, IngestDisposition.INGESTED, "new_file")
