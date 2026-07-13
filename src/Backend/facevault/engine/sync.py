import hashlib
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
import json
import numpy as np
from sqlalchemy.orm import Session
from facevault.db.models import Person, Photo, PersonSample, ExcludeFolder
from facevault.config import Config, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from facevault.engine.face_engine import FaceEngine

logger = logging.getLogger(__name__)


def _file_signature(path: Path) -> str | None:
    """SHA-256 of first 256 + last 256 bytes — fast content fingerprint.
    Returns None if the file is unreadable.
    """
    try:
        size = path.stat().st_size
        if size == 0:
            return "empty"
        with open(path, "rb") as fh:
            if size <= 512:
                data = fh.read()
            else:
                head = fh.read(256)
                fh.seek(size - 256)
                tail = fh.read(256)
                data = head + tail
        return hashlib.sha256(data).hexdigest()
    except Exception:
        return None


def is_excluded(path: Path, exclude_paths: list[Path]) -> bool:
    try:
        resolved_path = path.resolve()
        for ex in exclude_paths:
            if resolved_path == ex or resolved_path.is_relative_to(ex):
                return True
    except Exception:
        pass
    return False


def sync_folders_and_retrain(
    session: Session,
    cfg: Config,
    engine: FaceEngine,
    progress_cb=None
) -> dict:
    """Sync the database state with the output folder structure.
    If files were manually moved or renamed, update Photo records and
    re-extract face embeddings to update the Person's model.
    If folders/files were deleted, clean up the DB state and reset photo statuses.
    """
    output_dir = cfg.output_dir
    if not output_dir.exists():
        return {"status": "error", "message": f"Output directory {output_dir} does not exist"}

    if progress_cb:
        progress_cb(0, 1, "Phase 1/3 - Scanning directories & verifying metadata...")

    # Fetch all excluded paths
    exclude_rows = session.query(ExcludeFolder).all()
    exclude_paths = [Path(r.path).resolve() for r in exclude_rows]

    # Special folders to ignore for known persons
    special_dirs = {
        cfg.unknown_subdir.lower(),
        cfg.new_faces_subdir.lower(),
        cfg.no_face_subdir.lower(),
        "others",
    }

    # Step 1: Clean up invalid/deleted sample records
    samples = session.query(PersonSample).all()
    cleaned_samples = 0
    for s in samples:
        s_path = Path(s.file_path)
        if is_excluded(s_path, exclude_paths):
            continue
        if not s_path.exists():
            session.delete(s)
            cleaned_samples += 1
    session.flush()

    # Step 2: Detect deleted person folders
    import shutil
    active_person_names = {
        d.name for d in output_dir.iterdir()
        if d.is_dir() and d.name.lower() not in special_dirs and not d.name.startswith(".")
        and not is_excluded(d, exclude_paths)
    }
    
    db_persons = session.query(Person).all()
    deleted_persons_count = 0
    reset_photos_count = 0

    for person in db_persons:
        person_dir = output_dir / person.name
        if is_excluded(person_dir, exclude_paths):
            continue
        if person.name not in active_person_names:
            # The folder was deleted! Reset associated photos to pending
            person_photos = session.query(Photo).filter(Photo.person_id == person.id).all()
            for photo in person_photos:
                photo.person_id = None
                photo.current_path = None
                photo.status = "pending"
                photo.processed_at = None
                reset_photos_count += 1
            
            # Delete sample files on disk if any exist
            samples_dir = Path.home() / ".facevault" / "samples" / str(person.id)
            if samples_dir.exists():
                shutil.rmtree(str(samples_dir), ignore_errors=True)
            
            # Delete the Person
            session.delete(person)
            deleted_persons_count += 1
            
    session.flush()

    # Step 3: Scan remaining active output directories
    person_dirs = [
        d for d in output_dir.iterdir()
        if d.is_dir() and d.name.lower() not in special_dirs and not d.name.startswith(".")
        and not is_excluded(d, exclude_paths)
    ]

    all_person_files = []
    total_files = 0
    for p_dir in person_dirs:
        image_files = []
        for ext in list(IMAGE_EXTENSIONS) + list(VIDEO_EXTENSIONS):
            image_files.extend(p_dir.glob(f"*{ext}"))
            image_files.extend(p_dir.glob(f"*{ext.upper()}"))
        image_files = list(set(image_files))
        total_files += len(image_files)
        all_person_files.append((p_dir, image_files))

    processed_files = 0
    new_persons = 0
    updated_photos = 0
    new_samples_count = 0
    changed_person_ids = set()

    # Build maps of existing data to process offline
    samples = session.query(PersonSample).all()
    # signature-based cache: file_path → (signature, size, mtime)
    # Falls back to (size, mtime) comparison when signature is absent (legacy rows)
    cached_samples_map: dict[str, tuple] = {
        s.file_path: (
            getattr(s, "file_signature", None),  # may be None for older rows
            s.file_size,
            s.file_mtime,
        )
        for s in samples
    }
    cached_samples_obj_map: dict[str, list] = {}
    for s in samples:
        if s.file_path not in cached_samples_obj_map:
            cached_samples_obj_map[s.file_path] = []
        cached_samples_obj_map[s.file_path].append(s)

    # First, handle all person creation, photo matching, and photo resets in DB (fast metadata updates)
    person_ids_map = {}
    for p_dir, image_files in all_person_files:
        person_name = p_dir.name
        # Find or create person
        person = session.query(Person).filter(Person.name == person_name).first()
        if not person:
            person = Person(name=person_name)
            session.add(person)
            session.flush()
            new_persons += 1
            changed_person_ids.add(person.id)
        person_ids_map[person_name] = person.id

        image_paths_set = {str(img) for img in image_files}

        # Reset any DB Photo records that are no longer physically in this directory
        person_photos = session.query(Photo).filter(Photo.person_id == person.id).all()
        for photo in person_photos:
            if photo.current_path and photo.current_path not in image_paths_set:
                photo.person_id = None
                photo.current_path = None
                photo.status = "pending"
                photo.processed_at = None
                reset_photos_count += 1
                changed_person_ids.add(person.id)
        session.flush()

        for img_path in image_files:
            img_path_str = str(img_path)

            # Update/create Photo record (quick metadata)
            photo = session.query(Photo).filter(
                (Photo.current_path == img_path_str) | (Photo.original_path == img_path_str)
            ).first()
            if not photo:
                # Try finding by filename in case it was moved
                fname = img_path.name
                candidates = session.query(Photo).filter(
                    Photo.current_path.like(f"%{fname}") | Photo.original_path.like(f"%{fname}")
                ).all()
                for cand in candidates:
                    if cand.current_path and Path(cand.current_path).exists():
                        continue
                    photo = cand
                    break
                
            if photo:
                if photo.person_id != person.id or photo.current_path != img_path_str:
                    photo.person_id = person.id
                    photo.current_path = img_path_str
                    photo.status = "moved"
                    updated_photos += 1
                    changed_person_ids.add(person.id)
            else:
                photo = Photo(
                    original_path=img_path_str,
                    current_path=img_path_str,
                    person_id=person.id,
                    status="moved",
                    has_face=True
                )
                session.add(photo)
                updated_photos += 1
                changed_person_ids.add(person.id)

    # Commit metadata transaction to release read/write locks during compute
    session.commit()

    # Step 4: AI Computation Phase (Strictly outside of active transaction)
    new_embeddings_to_save = []
    engine_threshold = getattr(engine, "threshold", 0.50)

    for p_dir, image_files in all_person_files:
        person_name = p_dir.name
        person_id = person_ids_map[person_name]
        
        # Candidates list: list of (file_path_str, size, mtime, embedding, is_single_face_image)
        candidates = []
        
        # Get cached samples for this person to allow folder-level filtering over existing data
        person_samples = [s for s in samples if s.person_id == person_id]
        cached_by_path = {}
        for s in person_samples:
            if s.file_path not in cached_by_path:
                cached_by_path[s.file_path] = []
            cached_by_path[s.file_path].append(s)

        for img_path in image_files:
            img_path_str = str(img_path)
            processed_files += 1

            if progress_cb:
                progress_cb(processed_files, total_files,
                            f"Phase 2/3 - Analyzing faces in: {person_name}/{img_path.name}")

            try:
                stat = img_path.stat()
                current_size  = stat.st_size
                current_mtime = stat.st_mtime
            except Exception:
                current_size  = None
                current_mtime = None

            # ── Content-aware cache check ──────────────────────────────
            # 1. Compute signature only when size/mtime differ (cheap fast-path)
            current_sig: str | None = None
            is_cached = False

            if img_path_str in cached_samples_map:
                cached_sig, cached_size, cached_mtime = cached_samples_map[img_path_str]

                if (cached_size is not None and cached_size == current_size and
                        cached_mtime is not None and cached_mtime == current_mtime):
                    # Metadata unchanged → assume content unchanged (fast path)
                    is_cached = True
                    current_sig = cached_sig  # keep existing sig
                else:
                    # Metadata changed → check actual content via signature
                    current_sig = _file_signature(img_path)
                    if current_sig is not None and current_sig == cached_sig:
                        # Content identical despite metadata change (e.g. copy/touch)
                        is_cached = True
                        # Update stored mtime/size so next run is fast-path again
                        for s in cached_samples_obj_map.get(img_path_str, []):
                            s.file_size  = current_size
                            s.file_mtime = current_mtime
            else:
                # New file — compute signature for storage
                current_sig = _file_signature(img_path)
            # ─────────────────────────────────────────────────────────

            if is_cached and img_path_str in cached_by_path:
                file_samples = cached_by_path[img_path_str]
                is_video = img_path.suffix.lower() in {".mp4", ".avi", ".mov", ".mkv", ".flv"}
                is_single = (not is_video) and (len(file_samples) == 1)
                for s in file_samples:
                    emb = engine.embedding_from_json(s.embedding)
                    if emb is not None:
                        candidates.append(
                            (img_path_str, current_size, current_mtime, current_sig, emb, is_single)
                        )
            else:
                # File is new or content changed → re-extract embedding
                changed_person_ids.add(person_id)
                is_video = img_path.suffix.lower() in {".mp4", ".avi", ".mov", ".mkv", ".flv"}
                if is_video:
                    embs = engine.analyze_video_multiple_faces(img_path)
                    for emb in embs:
                        candidates.append(
                            (img_path_str, current_size, current_mtime, current_sig, emb, False)
                        )
                else:
                    res = engine.analyze_image(img_path)
                    if res.has_face:
                        is_single = (getattr(res, "face_count", 1) == 1)
                        candidates.append(
                            (img_path_str, current_size, current_mtime, current_sig, res.embedding, is_single)
                        )

        if not candidates:
            continue

        # Skip anchor mean and filtering for unchanged persons to prevent waking up CUDA/GPU contexts
        if person_id not in changed_person_ids:
            # For cached/unchanged persons, just populate directly without filtering
            for c in candidates:
                new_embeddings_to_save.append((person_id, c[0], c[1], c[2], c[3], c[4]))
            continue

        # Prioritize single-face images to find the anchor mean
        # candidates tuple: (path, size, mtime, sig, embedding, is_single)
        anchors = [c[4] for c in candidates if c[5] is True]
        anchor_mean = None
        
        if anchors:
            anchor_mean = np.mean(anchors, axis=0)
        else:
            # Fallback: cluster all embeddings in this folder to find the largest cluster (the main subject)
            all_embs = [c[4] for c in candidates]
            if all_embs:
                embs_arr = np.array(all_embs, dtype=np.float32)
                norms = np.linalg.norm(embs_arr, axis=1, keepdims=True)
                centroids = np.where(norms > 0, embs_arr / norms, 0.0)
                clusters = [[idx] for idx in range(len(all_embs))]

                while len(centroids) > 1:
                    sim = np.dot(centroids, centroids.T)
                    np.fill_diagonal(sim, -2.0)
                    max_idx = np.argmax(sim)
                    i, j = np.unravel_index(max_idx, sim.shape)
                    best_sim = sim[i, j]

                    if best_sim >= engine_threshold:
                        clusters[i].extend(clusters[j])
                        new_centroid = np.mean([all_embs[idx] for idx in clusters[i]], axis=0)
                        norm = np.linalg.norm(new_centroid)
                        centroids[i] = new_centroid / norm if norm > 0 else new_centroid
                        centroids = np.delete(centroids, j, axis=0)
                        clusters.pop(j)
                    else:
                        break

                if clusters:
                    largest_cluster = max(clusters, key=len)
                    anchor_mean = np.mean([all_embs[idx] for idx in largest_cluster], axis=0)

        # Helper cosine similarity
        def calc_similarity(a, b):
            if hasattr(engine, "cosine_sim"):
                return engine.cosine_sim(a, b)
            na, nb = np.linalg.norm(a), np.linalg.norm(b)
            return float(np.dot(a, b) / (na * nb)) if na > 0 and nb > 0 else 0.0

        # Filter candidates and keep only those matching the anchor_mean
        # candidates: (path, size, mtime, sig, embedding, is_single)
        if anchor_mean is not None:
            by_file: dict[str, list] = {}
            for c in candidates:
                by_file.setdefault(c[0], []).append(c)

            for path, file_cands in by_file.items():
                size, mtime, sig = file_cands[0][1], file_cands[0][2], file_cands[0][3]
                is_single = file_cands[0][5]

                if is_single:
                    new_embeddings_to_save.append((person_id, path, size, mtime, sig, file_cands[0][4]))
                else:
                    for c in file_cands:
                        emb = c[4]
                        if calc_similarity(emb, anchor_mean) >= engine_threshold:
                            new_embeddings_to_save.append((person_id, path, size, mtime, sig, emb))
        else:
            for c in candidates:
                new_embeddings_to_save.append((person_id, c[0], c[1], c[2], c[3], c[4]))

    # Step 5: Save and Retrain Phase
    # Surgical update: only delete+reinsert samples whose content actually changed.
    # Unchanged samples (same signature) are left untouched.

    # Collect paths that are being re-extracted in this run
    reextracted_paths: set[str] = {
        img_path_str
        for person_id, img_path_str, *_ in new_embeddings_to_save
        if person_id in changed_person_ids
    }

    # Delete ONLY the old samples for those specific files
    for img_path_str in reextracted_paths:
        for s in cached_samples_obj_map.get(img_path_str, []):
            session.delete(s)
    session.flush()

    # Insert fresh samples for changed files only
    # new_embeddings_to_save: (person_id, path, size, mtime, sig, emb)
    for person_id, img_path_str, size, mtime, sig, emb in new_embeddings_to_save:
        if person_id in changed_person_ids:
            sample = PersonSample(
                person_id=person_id,
                file_path=img_path_str,
                embedding=engine.embedding_to_json(emb),
                file_size=size,
                file_mtime=mtime,
            )
            # Store signature if column exists (graceful for older DB schemas)
            if hasattr(sample, "file_signature"):
                sample.file_signature = sig
            session.add(sample)
            new_samples_count += 1
    session.flush()

    if progress_cb:
        progress_cb(total_files, total_files, "Phase 3/3 - Recalculating face centroids and training models...")

    # Recalculate centroids ONLY for active persons who had changes
    for p_dir, _ in all_person_files:
        person_name = p_dir.name
        person = session.query(Person).filter(Person.name == person_name).first()
        if person and person.id in changed_person_ids:
            person_samples = session.query(PersonSample).filter(PersonSample.person_id == person.id).all()
            embeddings = [engine.embedding_from_json(s.embedding) for s in person_samples if s.embedding]
            if embeddings:
                centroids = engine.cluster_embeddings(embeddings)
                person.embedding_centroids = engine.centroids_to_json(centroids)
                person.sample_count = len(embeddings)
                
                # Calculate dynamic threshold
                # 1. Normalize centroids and embeddings
                try:
                    cents = np.array(centroids, dtype=np.float32)
                    norms_c = np.linalg.norm(cents, axis=1, keepdims=True)
                    norm_cents = np.where(norms_c > 0, cents / norms_c, 0.0)
                    
                    embs = np.array(embeddings, dtype=np.float32)
                    norms_e = np.linalg.norm(embs, axis=1, keepdims=True)
                    norm_embs = np.where(norms_e > 0, embs / norms_e, 0.0)
                    
                    # 2. For each sample, find max similarity with any centroid and assign to cluster
                    sims = []
                    cluster_sims = {} # maps centroid_idx -> list of similarities of samples belonging to it
                    
                    for e_norm in norm_embs:
                        # Vector dot product to get similarity with all centroids
                        dots = np.dot(norm_cents, e_norm)
                        centroid_idx = int(np.argmax(dots))
                        max_sim = float(dots[centroid_idx])
                        sims.append(max_sim)
                        cluster_sims.setdefault(centroid_idx, []).append(max_sim)
                        
                    # Calculate overall dynamic threshold
                    if sims:
                        person.average_similarity = float(np.mean(sims))
                    else:
                        person.average_similarity = None
                        
                    if sims and len(sims) >= 4:
                        mean_sim = float(np.mean(sims))
                        std_sim = float(np.std(sims))
                        raw_thresh = mean_sim - 2.0 * std_sim
                        dynamic_t = float(np.clip(raw_thresh, 0.35, 0.65))
                        person.dynamic_threshold = dynamic_t
                    else:
                        person.dynamic_threshold = 0.50
                        
                    # Calculate cluster-specific dynamic thresholds
                    cluster_thresholds = {}
                    for c_idx in range(len(centroids)):
                        c_sims = cluster_sims.get(c_idx, [])
                        # Minimum 3 samples per cluster to calculate a meaningful std
                        if len(c_sims) >= 3:
                            mu_c = float(np.mean(c_sims))
                            std_c = float(np.std(c_sims))
                            raw_t_c = mu_c - 2.0 * std_c
                            cluster_thresholds[c_idx] = float(np.clip(raw_t_c, 0.35, 0.65))
                        else:
                            # Fallback for small clusters: use person dynamic threshold if valid, else 0.50
                            cluster_thresholds[c_idx] = person.dynamic_threshold if person.dynamic_threshold is not None else 0.50
                            
                    # Serialize dictionary mapping cluster index to threshold
                    import json
                    person.dynamic_cluster_thresholds = json.dumps({str(k): v for k, v in cluster_thresholds.items()})
                except Exception as e:
                    logger.error("Failed to calculate dynamic threshold for %s: %s", person.name, e)
                    person.dynamic_threshold = 0.50
                    person.dynamic_cluster_thresholds = None
            else:
                person.embedding_centroids = None
                person.sample_count = 0
                person.dynamic_threshold = None
                person.dynamic_cluster_thresholds = None
            
            person.updated_at = datetime.now(timezone.utc)
            session.flush()

    session.commit()
    return {
        "status": "success",
        "new_persons": new_persons,
        "deleted_persons": deleted_persons_count,
        "updated_photos": updated_photos,
        "reset_photos": reset_photos_count,
        "new_samples": new_samples_count,
        "cleaned_samples": cleaned_samples
    }
