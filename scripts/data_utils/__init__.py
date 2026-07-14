"""
data_utils package
══════════════════
Utility functions to expose database queries, data retrieval, 
and processing helpers for analytics and utility scripts.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy.orm import Session
from facevault.db.database import get_session as _get_session, init_db as _init_db
from facevault.db.models import Person, Photo, Face, Subcluster, SubclusterMember, EventLog, StagingItem, Embedding

def init_database(db_path: Path | None = None) -> None:
    """Initializes the database connection."""
    _init_db(db_path)

def get_db_session() -> Session:
    """Creates and returns a new SQLAlchemy session."""
    return _get_session()

def get_all_persons(session: Session) -> list[Person]:
    """Retrieves all active persons from the database, excluding system reserve folders."""
    return session.query(Person).filter(
        Person.status != 'deleted',
        ~Person.display_name.in_(["DoNot_Scan", "Others", "donot_scan", "others"])
    ).all()

def get_person_by_id(session: Session, person_id: int) -> Person | None:
    """Retrieves a specific person by their database ID."""
    return session.query(Person).filter(Person.id == person_id).first()

def get_person_photos(session: Session, person_id: int) -> list[str]:
    """Retrieves all original photo file paths associated with a person."""
    results = (
        session.query(Photo.file_path)
        .join(Face, Photo.id == Face.photo_id)
        .join(SubclusterMember, Face.id == SubclusterMember.face_id)
        .join(Subcluster, SubclusterMember.subcluster_id == Subcluster.id)
        .filter(Subcluster.person_id == person_id)
        .distinct()
        .all()
    )
    return [r[0] for r in results]

def get_person_embeddings(session: Session, person_id: int) -> list[list[float]]:
    """Retrieves all face embedding vectors associated with a person's samples."""
    results = (
        session.query(Embedding.vector)
        .join(Face, Embedding.embedding_id == Face.embedding_id)
        .join(SubclusterMember, Face.face_id == SubclusterMember.face_id)
        .join(Subcluster, SubclusterMember.subcluster_id == Subcluster.subcluster_id)
        .filter(Subcluster.person_id == person_id)
        .all()
    )
    embeddings = []
    for r in results:
        try:
            import numpy as np
            vec = np.frombuffer(r[0], dtype=np.float32).tolist()
            embeddings.append(vec)
        except Exception:
            pass
    return embeddings

def get_event_logs(session: Session, filter_actor: str | None = None) -> list[EventLog]:
    """Retrieves system event logs, optionally filtered by the actor name."""
    query = session.query(EventLog)
    if filter_actor and filter_actor != 'all':
        query = query.filter(EventLog.actor == filter_actor)
    return query.order_by(EventLog.timestamp.desc()).all()

def get_staging_items(session: Session) -> list[StagingItem]:
    """Retrieves all unresolved staging items (status is 'pending')."""
    return session.query(StagingItem).filter(StagingItem.status == 'pending').all()
