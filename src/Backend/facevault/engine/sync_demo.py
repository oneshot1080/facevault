# src/Backend/facevault/engine/sync_demo.py
import json
import logging
import shutil
import hashlib
from pathlib import Path
import numpy as np
from datetime import datetime
from sqlalchemy.orm import Session

from facevault.db.models import Person, Subcluster, SubclusterMember, Face, Embedding, Photo, ModelVersion
from facevault.engine.face_engine import FaceEngine

logger = logging.getLogger(__name__)

def calculate_file_signature(path: Path) -> str | None:
    """Generate a quick 512-byte head-tail signature for duplicate detection."""
    try:
        if not path.is_file():
            return None
        size = path.stat().st_size
        if size == 0:
            return "empty"
        
        with open(path, "rb") as f:
            if size <= 512:
                data = f.read()
            else:
                head = f.read(256)
                f.seek(size - 256)
                tail = f.read(256)
                data = head + tail
                
        return hashlib.sha256(data).hexdigest()
    except Exception:
        return None

def merge_demo_to_main(session: Session, engine: FaceEngine, progress_cb=None) -> dict:
    """Move files from Downloads/DEMO to Downloads/TONG_HOP_ANH, avoiding overwrites and syncing DB."""
    demo_dir = Path.home() / "Downloads" / "DEMO"
    target_dir = Path.home() / "Downloads" / "TONG_HOP_ANH"
    
    if not demo_dir.exists():
        return {"status": "error", "message": "Source directory Downloads/DEMO does not exist"}
        
    target_dir.mkdir(parents=True, exist_ok=True)
    
    special_dirs = {"no_face", "new_faces", "others", "unknown", "unclassified"}
    moved_count = 0
    skipped_count = 0
    collisions_resolved = 0
    
    # Ensure model version exists
    model_ver = session.query(ModelVersion).filter_by(model_name="buffalo_l", version_tag="latest").first()
    if not model_ver:
        model_ver = ModelVersion(model_name="buffalo_l", version_tag="latest", dim=512, activated_at=datetime.utcnow())
        session.add(model_ver)
        session.flush()

    # Index all existing file signatures in target_dir to detect duplicate contents
    dest_signatures = set()
    for p in target_dir.rglob("*"):
        if p.is_file() and p.suffix.lower() in [".jpg", ".jpeg", ".png"]:
            sig = calculate_file_signature(p)
            if sig:
                dest_signatures.add(sig)
    
    # Pre-scan files to report accurate progress counts
    files_to_move = []
    for sub_dir in demo_dir.iterdir():
        if not sub_dir.is_dir() or sub_dir.name.startswith(".") or sub_dir.name.lower() in special_dirs:
            continue
        for file_path in sub_dir.iterdir():
            if file_path.is_file() and file_path.suffix.lower() in [".jpg", ".jpeg", ".png"]:
                files_to_move.append((sub_dir, file_path))
                
    total_files = len(files_to_move)
    person_cache = {}
    
    for i, (sub_dir, file_path) in enumerate(files_to_move):
        src_sig = calculate_file_signature(file_path)
        if src_sig and src_sig in dest_signatures:
            if progress_cb:
                progress_cb(i + 1, total_files, f"Skipping duplicate: {sub_dir.name}/{file_path.name}")
            skipped_count += 1
            continue
            
        if progress_cb:
            progress_cb(i + 1, total_files, f"Copying: {sub_dir.name}/{file_path.name}")
            
        dest_sub_dir = target_dir / sub_dir.name
        dest_sub_dir.mkdir(parents=True, exist_ok=True)
        
        person = None
        if sub_dir.name not in person_cache:
            person = session.query(Person).filter(Person.display_name == sub_dir.name).first()
            if not person:
                person = Person(display_name=sub_dir.name, status="active")
                session.add(person)
                session.flush()
            person_cache[sub_dir.name] = person
        else:
            person = person_cache[sub_dir.name]
                
        dest_file_path = dest_sub_dir / file_path.name
        
        # Resolve name collision
        if dest_file_path.exists() and dest_file_path.resolve() != file_path.resolve():
            stem, suffix = dest_file_path.stem, dest_file_path.suffix
            counter = 1
            while dest_file_path.exists():
                dest_file_path = dest_sub_dir / f"{stem}_{counter}{suffix}"
                counter += 1
            collisions_resolved += 1
            
        try:
            shutil.copy2(str(file_path), str(dest_file_path))
            moved_count += 1
            if src_sig:
                dest_signatures.add(src_sig)
            
            # DB sync
            file_hash = src_sig or calculate_file_signature(dest_file_path) or str(dest_file_path)
            photo = session.query(Photo).filter_by(file_hash=file_hash).first()
            if not photo:
                photo = Photo(file_path=str(dest_file_path), file_hash=file_hash, status="active")
                session.add(photo)
                session.flush()
            
            # Detect face
            res = engine.analyze_image(str(dest_file_path))
            if res.has_face and res.embedding is not None:
                # Save embedding
                emb = Embedding(vector=res.embedding.astype(np.float32).tobytes(), dim=512)
                session.add(emb)
                session.flush()
                
                # Create Face
                face = Face(
                    photo_id=photo.photo_id,
                    bbox_x=float(res.bbox[0]), bbox_y=float(res.bbox[1]),
                    bbox_w=float(res.bbox[2] - res.bbox[0]), bbox_h=float(res.bbox[3] - res.bbox[1]),
                    detection_confidence=float(res.det_score),
                    quality_score=1.0,
                    embedding_id=emb.embedding_id,
                    model_version_id=model_ver.model_version_id
                )
                session.add(face)
                session.flush()
                
                # Find or create subcluster for Person
                sub = None
                if person.primary_subcluster_id:
                    sub = session.get(Subcluster, person.primary_subcluster_id)
                if not sub:
                    sub = Subcluster(
                        person_id=person.person_id,
                        exemplar_face_ids=json.dumps([]),
                        centroid_vector=None,
                        member_count=0,
                        status="active"
                    )
                    session.add(sub)
                    session.flush()
                    person.primary_subcluster_id = sub.subcluster_id
                
                # Add Subcluster Member
                member = SubclusterMember(
                    subcluster_id=sub.subcluster_id,
                    face_id=face.face_id,
                    distance_to_nearest_exemplar=0.0,
                    assigned_at=datetime.utcnow(),
                    assignment_method="manual"
                )
                session.add(member)
                
                # Update subexemplars
                ex_ids = json.loads(sub.exemplar_face_ids) if sub.exemplar_face_ids else []
                if len(ex_ids) < 8:
                    ex_ids.append(face.face_id)
                sub.exemplar_face_ids = json.dumps(ex_ids)
                sub.member_count += 1
                
            session.flush()
        except Exception as e:
            logger.error("Failed to copy or process %s: %s", file_path, e)
            
    session.commit()
    
    return {
        "status": "success",
        "moved_files": moved_count,
        "skipped_files": skipped_count,
        "collisions_resolved": collisions_resolved
    }
