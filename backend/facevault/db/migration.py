import json
import sqlite3
import numpy as np
from facevault.core.uow import UnitOfWork
from facevault.db.models import Person, Subcluster, Face, Embedding, Photo

def migrate_legacy_db(uow: UnitOfWork, conn: sqlite3.Connection):
    cursor = conn.cursor()
    
    # Query legacy persons
    try:
        cursor.execute("SELECT id, name, embedding_mean FROM persons")
        legacy_persons = cursor.fetchall()
    except sqlite3.OperationalError:
        # Tables don't exist, skip migration
        return
        
    for p_id, p_name, old_mean_str in legacy_persons:
        # Check if already migrated
        existing = uow.session.query(Person).filter_by(display_name=p_name).first()
        if existing:
            continue
            
        # Create new Person
        new_person = Person(
            display_name=p_name,
            status="active"
        )
        uow.session.add(new_person)
        uow.session.flush()
        
        # Load legacy samples for this person to build Subcluster
        cursor.execute("SELECT file_path, embedding FROM person_samples WHERE person_id = ?", (p_id,))
        samples = cursor.fetchall()
        
        face_ids = []
        for file_path, emb_str in samples:
            # Register Photo
            photo = Photo(
                file_path=file_path,
                file_hash=file_path,  # Fallback for legacy
                status="active"
            )
            uow.session.add(photo)
            uow.session.flush()
            
            # Save Embedding vector
            emb_vec = np.array(json.loads(emb_str), dtype=np.float32)
            emb = Embedding(
                vector=emb_vec.tobytes(),
                dim=len(emb_vec)
            )
            uow.session.add(emb)
            uow.session.flush()
            
            # Register Face
            face = Face(
                photo_id=photo.photo_id,
                embedding_id=emb.embedding_id,
                bbox_x=0.0, bbox_y=0.0, bbox_w=100.0, bbox_h=100.0,
                quality_score=1.0
            )
            uow.session.add(face)
            uow.session.flush()
            face_ids.append(face.face_id)
            
        # Create Subcluster
        if face_ids:
            sub = Subcluster(
                person_id=new_person.person_id,
                exemplar_face_ids=json.dumps(face_ids[:8]), # Max 8
                member_count=len(face_ids),
                status="active"
            )
            uow.session.add(sub)
            uow.session.flush()
            new_person.primary_subcluster_id = sub.subcluster_id
            
        uow.event_log.add_log(
            event_type="bulk_import_clustered",
            actor="system",
            target_type="person",
            target_id=new_person.person_id,
            trigger_reason={"reason": "schema_migration_legacy_import"}
        )
