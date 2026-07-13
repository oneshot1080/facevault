"""Directory scanner that feeds images to FaceEngine."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional
import numpy as np

from facevault.engine.face_engine import FaceEngine, FaceResult, PersonRecord

logger = logging.getLogger(__name__)


@dataclass
class ScanProgress:
    total:      int = 0
    processed:  int = 0
    moved:      int = 0
    fallback:   int = 0
    errors:     int = 0
    current_file: str = ""
    running:    bool = False
    finished:   bool = False
    started_at: Optional[datetime] = None

    @property
    def percent(self) -> int:
        if self.total == 0:
            return 0
        return int(self.processed / self.total * 100)


@dataclass
class ScanResult:
    photo_path:  str
    has_face:    bool
    person_id:   Optional[int]
    person_name: Optional[str]
    confidence:  float
    dest_path:   Optional[str]
    status:      str   # moved / new_face / no_face / fallback / error
    error_msg:   Optional[str] = None
    face_count:  int = 0


# ---------------------------------------------------------------------------

class PhotoScanner:
    """Scans directories, classifies photos, moves them to the right folder."""

    SUPPORTED_EXT: frozenset[str] = FaceEngine.SUPPORTED_EXT

    def __init__(
        self,
        engine: FaceEngine,
        output_dir: Path,
        threshold: float,
        unknown_subdir:   str = "Unknown",
        new_faces_subdir: str = "New_Faces",
        no_face_subdir:   str = "No_Face",
        session = None,
        scan_depth: str = "0",
    ) -> None:
        self.engine           = engine
        self.output_dir       = output_dir
        self.threshold        = threshold
        self.unknown_subdir   = unknown_subdir
        self.new_faces_subdir = new_faces_subdir
        self.no_face_subdir   = no_face_subdir
        self.session          = session
        self.scan_depth       = scan_depth

    # ------------------------------------------------------------------

    def collect_images(
        self,
        scan_paths: list[Path],
        exclude_paths: list[Path],
        stop_flag: Optional[list[bool]] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> list[Path]:
        """Recursively collect image files, skipping and pruning excluded paths."""
        exclude_resolved = {p.resolve() for p in exclude_paths}
        found: list[Path] = []

        for root in scan_paths:
            if stop_flag and stop_flag[0]:
                break
            root = Path(root).resolve()
            if not root.exists():
                logger.warning("Scan path does not exist: %s", root)
                continue
            
            if on_log:
                try:
                    on_log(f"[dim]Reading directory: {root}[/dim]")
                except Exception:
                    pass
                
            try:
                max_depth = None
                if self.scan_depth != "*":
                    try:
                        max_depth = int(self.scan_depth)
                    except ValueError:
                        max_depth = 0

                for dirpath, dirnames, filenames in os.walk(root):
                    if stop_flag and stop_flag[0]:
                        break

                    try:
                        rel_path = Path(dirpath).relative_to(root)
                        current_depth = len(rel_path.parts)
                    except Exception:
                        current_depth = 0

                    # Prune excluded directories in-place to prevent entering them
                    valid_dirs = []
                    for d in dirnames:
                        d_path = Path(dirpath) / d
                        try:
                            resolved_d = d_path.resolve()
                            if not any(resolved_d.is_relative_to(ex) for ex in exclude_resolved):
                                valid_dirs.append(d)
                        except Exception:
                            pass

                    if max_depth is not None and current_depth >= max_depth:
                        dirnames[:] = []
                    else:
                        dirnames[:] = valid_dirs

                    # Filter filenames by supported image extensions
                    for f in filenames:
                        if stop_flag and stop_flag[0]:
                            break
                        ext = os.path.splitext(f)[1].lower()
                        if ext in self.SUPPORTED_EXT:
                            found.append(Path(dirpath) / f)
            except Exception as e:
                logger.error("Error traversing %s: %s", root, e)

        logger.info("Collected %d images from %d paths", len(found), len(scan_paths))
        return found

    # ------------------------------------------------------------------

    def process_image(
        self,
        img_path: Path,
        persons: list[PersonRecord],
        progress: ScanProgress,
        on_result: Optional[Callable[[ScanResult], None]] = None,
    ) -> ScanResult:
        """Run face analysis + matching for a single image."""
        from facevault.engine.organizer import FileOrganizer

        result_face: FaceResult = self.engine.analyze_image(img_path)
        organizer = FileOrganizer(self.output_dir)

        if result_face.error:
            dest = organizer.move_file(img_path, self.output_dir / self.no_face_subdir)
            r = ScanResult(
                photo_path=str(img_path),
                has_face=False,
                person_id=None,
                person_name=None,
                confidence=0.0,
                dest_path=str(dest) if dest else None,
                status="error",
                error_msg=result_face.error,
            )
        elif not result_face.has_face:
            is_person = self._is_person_in_image(img_path)
            subfolder = self.no_face_subdir if is_person else "Others"
            dest = organizer.move_file(img_path, self.output_dir / subfolder)
            r = ScanResult(
                photo_path=str(img_path),
                has_face=False,
                person_id=None,
                person_name=None,
                confidence=0.0,
                dest_path=str(dest) if dest else None,
                status="no_face",
                face_count=0,
            )
        else:
            best_person = None
            best_score = 0.0

            # Prioritize matching any of the detected faces to a known person
            embeddings = getattr(result_face, "embeddings", None) or [result_face.embedding]
            for emb in embeddings:
                matched_person, match_score = self.engine.match(emb, persons)
                if matched_person is not None and match_score >= self.threshold:
                    if match_score > best_score:
                        best_score = match_score
                        best_person = matched_person

            if best_person is not None:
                person = best_person
                score = best_score
            else:
                person, score = self.engine.match(result_face.embedding, persons)

            if person is None or score < self.threshold:
                # Unknown or new face - dynamically cluster into a new Person_X!
                if self.session:
                    from facevault.db.models import Person, PersonSample
                    
                    # 1. Find next Person_X name
                    results = self.session.query(Person.name).filter(Person.name.like("Person_%")).all()
                    existing_ids = []
                    for res in results:
                        name = res[0]
                        try:
                            num = int(name.split("_")[1])
                            existing_ids.append(num)
                        except (IndexError, ValueError):
                            pass
                    next_id = 1
                    while next_id in existing_ids:
                        next_id += 1
                    new_name = f"Person_{next_id}"

                    # 2. Create Person record
                    new_p_db = Person(name=new_name)
                    self.session.add(new_p_db)
                    self.session.flush()

                    # 3. Create PersonSample record(s) and compute mean
                    if img_path.suffix.lower() in {".mp4", ".avi", ".mov", ".mkv", ".flv"}:
                        video_embeddings = self.engine.analyze_video_multiple_faces(img_path)
                        for emb in video_embeddings:
                            sample_row = PersonSample(
                                person_id=new_p_db.id,
                                file_path=str(img_path),
                                embedding=self.engine.embedding_to_json(emb)
                            )
                            self.session.add(sample_row)
                        
                        if video_embeddings:
                            centroids = self.engine.cluster_embeddings(video_embeddings)
                            new_p_db.embedding_centroids = self.engine.centroids_to_json(centroids)
                            new_p_db.sample_count = len(video_embeddings)
                            active_centroids = centroids
                            active_count = len(video_embeddings)
                        else:
                            new_p_db.embedding_centroids = self.engine.centroids_to_json([result_face.embedding])
                            new_p_db.sample_count = 1
                            active_centroids = [result_face.embedding]
                            active_count = 1
                    else:
                        sample_row = PersonSample(
                            person_id=new_p_db.id,
                            file_path=str(img_path),
                            embedding=self.engine.embedding_to_json(result_face.embedding)
                        )
                        self.session.add(sample_row)
                        new_p_db.embedding_centroids = self.engine.centroids_to_json([result_face.embedding])
                        new_p_db.sample_count = 1
                        active_centroids = [result_face.embedding]
                        active_count = 1

                    self.session.flush()

                    # 5. Append to the list of active persons for matching in subsequent loop iterations
                    person_rec = PersonRecord(
                        id=new_p_db.id,
                        name=new_name,
                        embedding_centroids=active_centroids,
                        sample_count=active_count
                    )
                    persons.append(person_rec)
                    
                    # 6. Move the photo to the new person folder
                    person_dir = self.output_dir / new_name
                    dest = organizer.move_file(img_path, person_dir)
                    r = ScanResult(
                        photo_path=str(img_path),
                        has_face=True,
                        person_id=new_p_db.id,
                        person_name=new_name,
                        confidence=score,
                        dest_path=str(dest) if dest else None,
                        status="moved",
                        face_count=result_face.face_count,
                    )
                else:
                    dest = organizer.move_file(
                        img_path, self.output_dir / "Others"
                    )
                    r = ScanResult(
                        photo_path=str(img_path),
                        has_face=True,
                        person_id=None,
                        person_name=None,
                        confidence=score,
                        dest_path=str(dest) if dest else None,
                        status="no_face",
                        face_count=result_face.face_count,
                    )
            else:
                person_dir = self.output_dir / person.name
                dest = organizer.move_file(img_path, person_dir)
                r = ScanResult(
                    photo_path=str(img_path),
                    has_face=True,
                    person_id=person.id,
                    person_name=person.name,
                    confidence=score,
                    dest_path=str(dest) if dest else None,
                    status="moved",
                    face_count=result_face.face_count,
                )

        progress.processed += 1
        progress.current_file = img_path.name
        if r.status == "moved":
            progress.moved += 1
        elif r.status == "error":
            progress.errors += 1
        else:
            progress.fallback += 1

        if on_result:
            try:
                on_result(r)
            except Exception:
                pass

        try:
            from facevault.audit import log_audit_event
            log_audit_event("photo_scanned", {
                "photo_path": str(img_path),
                "dest_path": r.dest_path,
                "person_id": r.person_id,
                "person_name": r.person_name,
                "confidence": r.confidence,
                "status": r.status,
                "has_face": r.has_face,
                "face_count": r.face_count,
                "error_msg": r.error_msg,
            })
        except Exception as e:
            logger.error("Failed to write photo_scanned audit log: %s", e)

        return r

    # ------------------------------------------------------------------

    def scan(
        self,
        scan_paths:    list[Path],
        exclude_paths: list[Path],
        persons:       list[PersonRecord],
        progress:      ScanProgress,
        on_result:     Optional[Callable[[ScanResult], None]] = None,
        on_start:      Optional[Callable[[int], None]] = None,
        on_log:        Optional[Callable[[str], None]] = None,
        stop_flag:     Optional[list[bool]] = None,   # [True] to abort
    ) -> list[ScanResult]:
        """Full blocking scan. Call from a background thread."""
        try:
            from facevault.audit import log_audit_event
            log_audit_event("scan_started", {
                "scan_paths": [str(p) for p in scan_paths],
                "exclude_paths": [str(p) for p in exclude_paths],
            })
        except Exception as e:
            logger.error("Failed to write scan_started audit log: %s", e)

        images = self.collect_images(scan_paths, exclude_paths, stop_flag, on_log)
        progress.total      = len(images)
        progress.processed  = 0
        progress.moved      = 0
        progress.fallback   = 0
        progress.errors     = 0
        progress.running    = True
        progress.finished   = False
        progress.started_at = datetime.now(timezone.utc)

        if on_start:
            try:
                on_start(progress.total)
            except Exception:
                pass

        results: list[ScanResult] = []
        for img in images:
            if stop_flag and stop_flag[0]:
                logger.info("Scan aborted by stop_flag")
                break
            
            # Send immediate "processing" update to UI so the user sees the file name before processing starts
            progress.current_file = img.name
            if on_result:
                try:
                    on_result(ScanResult(
                        photo_path=str(img),
                        has_face=False,
                        person_id=None,
                        person_name=None,
                        confidence=0.0,
                        dest_path=None,
                        status="processing",
                    ))
                except Exception:
                    pass

            r = self.process_image(img, persons, progress, on_result)
            results.append(r)

        progress.running  = False
        progress.finished = True

        try:
            from facevault.audit import log_audit_event
            aborted = bool(stop_flag and stop_flag[0])
            log_audit_event("scan_finished", {
                "total": progress.total,
                "processed": progress.processed,
                "moved": progress.moved,
                "new": progress.fallback,
                "errors": progress.errors,
                "aborted": aborted,
            })
        except Exception as e:
            logger.error("Failed to write scan_finished audit log: %s", e)

        # Update last_scanned in database for each scanned folder
        if self.session:
            try:
                from facevault.db.models import ScanFolder
                for path in scan_paths:
                    path_str = str(path.resolve())
                    folder = self.session.query(ScanFolder).filter(
                        (ScanFolder.path == path_str) | (ScanFolder.path == str(path))
                    ).first()
                    if folder:
                        folder.last_scanned = datetime.utcnow()
                self.session.commit()
            except Exception as e:
                logger.error("Failed to update last_scanned: %s", e)

        return results

    def _is_person_in_image(self, img_path: Path) -> bool:
        """Use OpenCV HOG pedestrian detector to see if a body is present."""
        try:
            import cv2
            import numpy as np

            # Safe read to support Unicode paths on Windows
            if img_path.suffix.lower() in {".mp4", ".avi", ".mov", ".mkv", ".flv"}:
                cap = cv2.VideoCapture(str(img_path))
                if not cap.isOpened():
                    return False
                total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                if total_frames <= 0:
                    cap.release()
                    return False

                if not hasattr(cv2, "HOGDescriptor"):
                    cap.release()
                    return False

                hog = cv2.HOGDescriptor()
                hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())

                ratios = [0.02, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.98]
                frame_indices = [int(total_frames * r) for r in ratios]

                person_detected = False
                for idx in frame_indices:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                    ret, frame = cap.read()
                    if not ret or frame is None:
                        continue

                    # Resize frame for speed
                    h, w = frame.shape[:2]
                    max_size = 400
                    if max(h, w) > max_size:
                        scale = max_size / max(h, w)
                        frame = cv2.resize(frame, (int(w * scale), int(h * scale)))

                    rects, weights = hog.detectMultiScale(
                        frame,
                        winStride=(8, 8),
                        padding=(8, 8),
                        scale=1.05
                    )
                    if len(rects) > 0:
                        person_detected = True
                        break

                cap.release()
                return person_detected

            elif img_path.suffix.lower() in {".heic", ".heif"}:
                try:
                    from PIL import Image
                    from pillow_heif import register_heif_opener
                    register_heif_opener()

                    pil_img = Image.open(str(img_path))
                    rgb = np.array(pil_img.convert("RGB"))
                    img = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
                except ImportError:
                    return False
            else:
                nparr = np.fromfile(str(img_path), dtype=np.uint8)
                img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
                if img is None:
                    return False

            if not hasattr(cv2, "HOGDescriptor"):
                return False

            # Resize image to speed up HOG detection
            h, w = img.shape[:2]
            max_size = 400
            if max(h, w) > max_size:
                scale = max_size / max(h, w)
                img = cv2.resize(img, (int(w * scale), int(h * scale)))

            hog = cv2.HOGDescriptor()
            hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())

            # Detect people
            rects, weights = hog.detectMultiScale(
                img,
                winStride=(8, 8),
                padding=(8, 8),
                scale=1.05
            )
            return len(rects) > 0
        except Exception as e:
            return False
