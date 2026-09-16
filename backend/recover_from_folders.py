# src/Backend/recover_from_folders.py
import os
import sys
import hashlib
import json
from pathlib import Path
from datetime import datetime
import numpy as np

# Adjust path to find facevault
sys.path.append(str(Path(__file__).parent))

from facevault.db.database import init_db, get_session
from facevault.db.models import Person, Subcluster, SubclusterMember, Face, Embedding, Photo, ModelVersion
from facevault.core.uow import UnitOfWork
from facevault.engine.face_engine import FaceEngine
from facevault.core.exemplars import update_exemplars
from facevault.core.library_paths import SYSTEM_DIRECTORIES

def recover_database(classified_root: str):
    print(f"Initializing database...")
    init_db()
    
    session_factory = lambda: get_session()
    uow = UnitOfWork(session_factory)
    
    print("Initializing AI Face Engine...")
    face_engine = FaceEngine()
    face_engine.initialize()
    
    root_path = Path(classified_root)
    if not root_path.exists():
        print(f"Error: Path {classified_root} does not exist.")
        return

    # Create model version if not exists
    with uow:
        model_ver = uow.session.query(ModelVersion).filter_by(model_name="buffalo_l", version_tag="latest").first()
        if not model_ver:
            model_ver = ModelVersion(model_name="buffalo_l", version_tag="latest", dim=512, activated_at=datetime.utcnow())
            uow.session.add(model_ver)
        uow.commit()

    # Scan directories
    excluded_names = {d.casefold() for d in SYSTEM_DIRECTORIES} | {
        "low_quality", "unclassified", "temp", "trash", "ignore", ".thumbnails"
    }
    for person_dir in root_path.iterdir():
        if not person_dir.is_dir() or person_dir.name.casefold() in excluded_names:
            continue
            
        person_name = person_dir.name
        print(f"\nRecovering Person: {person_name}...")
        
        with uow:
            # Check if person already exists
            person = uow.session.query(Person).filter_by(display_name=person_name, status="active").first()
            if not person:
                person = Person(display_name=person_name, status="active")
                uow.session.add(person)
                uow.session.flush()
            
            # Find all images in this person's directory
            images = [p for p in person_dir.glob("*") if p.suffix.lower() in [".jpg", ".jpeg", ".png"]]
            if not images:
                print(f"  No images found in {person_dir}")
                continue
                
            # Create or get primary subcluster
            sub = None
            if person.primary_subcluster_id:
                sub = uow.session.get(Subcluster, person.primary_subcluster_id)
            if not sub:
                sub = Subcluster(
                    person_id=person.person_id,
                    exemplar_face_ids=json.dumps([]),
                    centroid_vector=None,
                    member_count=0,
                    status="active"
                )
                uow.session.add(sub)
                uow.session.flush()
                person.primary_subcluster_id = sub.subcluster_id
                
            ex_ids = json.loads(sub.exemplar_face_ids) if sub.exemplar_face_ids else []
            ex_vectors = []
            
            model_ver = uow.session.query(ModelVersion).filter_by(model_name="buffalo_l", version_tag="latest").first()
            
            for img_path in images:
                print(f"  Processing image: {img_path.name}...")
                try:
                    # Calculate hash
                    with open(img_path, "rb") as f:
                        file_hash = hashlib.sha256(f.read()).hexdigest()
                        
                    # Check if Photo already exists
                    photo = uow.session.query(Photo).filter_by(file_hash=file_hash).first()
                    if not photo:
                        photo = Photo(file_path=str(img_path), file_hash=file_hash, status="active")
                        uow.session.add(photo)
                        uow.session.flush()
                        
                    # Detect face
                    res = face_engine.analyze_image(str(img_path))
                    if not res.has_face or res.embedding is None:
                        print(f"    No face detected in {img_path.name}, skipping.")
                        continue
                        
                    # Save Embedding
                    emb = Embedding(vector=res.embedding.astype(np.float32).tobytes(), dim=512)
                    uow.session.add(emb)
                    uow.session.flush()
                    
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
                    uow.session.add(face)
                    uow.session.flush()
                    
                    # Add Subcluster Member
                    member = SubclusterMember(
                        subcluster_id=sub.subcluster_id,
                        face_id=face.face_id,
                        distance_to_nearest_exemplar=0.0,
                        assignment_method="manual"
                    )
                    uow.session.add(member)
                    
                    # Update exemplars list
                    if len(ex_ids) < 8:
                        ex_ids.append(face.face_id)
                        ex_vectors.append(res.embedding.astype(np.float32))
                    else:
                        updated_exs = update_exemplars(ex_vectors, res.embedding.astype(np.float32))
                        # Keep it simple, shift and append
                        ex_ids = ex_ids[1:] + [face.face_id]
                        ex_vectors = ex_vectors[1:] + [res.embedding.astype(np.float32)]
                        
                    sub.member_count += 1
                except Exception as ex:
                    print(f"    Error processing {img_path.name}: {ex}")
                    
            sub.exemplar_face_ids = json.dumps(ex_ids)
            if ex_vectors:
                sub.centroid_vector = np.mean(ex_vectors, axis=0).astype(np.float32).tobytes()
                
            uow.commit()
            print(f"  Successfully recovered {person_name} with {sub.member_count} member(s).")
            
    print("\nDatabase recovery completed successfully!")

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Recover database from classified folders")
    parser.add_argument("root", help="Path to the classified root directory")
    args = parser.parse_args()
    recover_database(args.root)
