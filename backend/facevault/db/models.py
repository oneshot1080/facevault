from datetime import datetime
from sqlalchemy import BLOB, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase

class Base(DeclarativeBase):
    pass

class Photo(Base):
    __tablename__ = 'photos'
    photo_id = Column(Integer, primary_key=True)
    file_path = Column(Text, nullable=False)
    file_hash = Column(Text, nullable=False, unique=True)
    taken_at = Column(DateTime)
    imported_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    width = Column(Integer)
    height = Column(Integer)
    import_batch_id = Column(Text)
    status = Column(Text) # 'active', 'corrupt', 'unreadable', 'deleted'


class PhotoLocation(Base):
    __tablename__ = 'photo_locations'
    __table_args__ = (
        Index('ux_photo_locations_path', 'path', unique=True),
        Index('ix_photo_locations_photo', 'photo_id'),
        Index('ux_photo_locations_person', 'photo_id', 'person_id', unique=True),
    )
    location_id = Column(Integer, primary_key=True)
    photo_id = Column(Integer, ForeignKey('photos.photo_id'), nullable=False)
    path = Column(Text, nullable=False)
    role = Column(Text, nullable=False)
    person_id = Column(Integer, ForeignKey('persons.person_id'), nullable=True)
    content_hash = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class Embedding(Base):
    __tablename__ = 'embeddings'
    embedding_id = Column(Integer, primary_key=True)
    vector = Column(BLOB, nullable=False)
    dim = Column(Integer, nullable=False)
    model_version_id = Column(Integer, ForeignKey('model_versions.model_version_id'), nullable=True)

class Face(Base):
    __tablename__ = 'faces'
    face_id = Column(Integer, primary_key=True)
    photo_id = Column(Integer, ForeignKey('photos.photo_id'))
    bbox_x = Column(Float)
    bbox_y = Column(Float)
    bbox_w = Column(Float)
    bbox_h = Column(Float)
    detection_confidence = Column(Float)
    quality_score = Column(Float)
    pose_yaw = Column(Float)
    pose_pitch = Column(Float)
    embedding_id = Column(Integer, ForeignKey('embeddings.embedding_id'))
    model_version_id = Column(Integer, ForeignKey('model_versions.model_version_id'))
    created_at = Column(DateTime, default=datetime.utcnow)

class Body(Base):
    __tablename__ = 'bodies'
    body_id = Column(Integer, primary_key=True)
    photo_id = Column(Integer, ForeignKey('photos.photo_id'))
    bbox_x = Column(Float)
    bbox_y = Column(Float)
    bbox_w = Column(Float)
    bbox_h = Column(Float)
    detection_confidence = Column(Float)
    linked_face_id = Column(Integer, ForeignKey('faces.face_id'), nullable=True)

class Subcluster(Base):
    __tablename__ = 'subclusters'
    subcluster_id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey('persons.person_id'), nullable=True)
    exemplar_face_ids = Column(Text)
    centroid_vector = Column(BLOB)
    member_count = Column(Integer, default=0)
    intra_mean = Column(Float)
    intra_std = Column(Float)
    status = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class Person(Base):
    __tablename__ = 'persons'
    person_id = Column(Integer, primary_key=True)
    display_name = Column(Text)
    primary_subcluster_id = Column(Integer)
    created_at = Column(DateTime, default=datetime.utcnow)
    status = Column(Text)
    custom_threshold = Column(Float, nullable=True)
    dynamic_threshold = Column(Float, nullable=True)
    average_similarity = Column(Float, nullable=True)

class SubclusterMember(Base):
    __tablename__ = 'subcluster_members'
    subcluster_id = Column(Integer, ForeignKey('subclusters.subcluster_id'), primary_key=True)
    face_id = Column(Integer, ForeignKey('faces.face_id'), primary_key=True)
    distance_to_nearest_exemplar = Column(Float)
    assignment_method = Column(Text)
    assigned_at = Column(DateTime, default=datetime.utcnow)

class StagingItem(Base):
    __tablename__ = 'staging_items'
    __table_args__ = (Index('ix_staging_unresolved_review', 'resolution', 'review_state', 'created_at'),)
    staging_id = Column(Integer, primary_key=True)
    item_type = Column(Text)
    payload_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime)
    resolution = Column(Text)
    photo_id = Column(Integer, ForeignKey('photos.photo_id'), nullable=True)
    representative_face_id = Column(Integer, ForeignKey('faces.face_id'), nullable=True)
    subcluster_id = Column(Integer, ForeignKey('subclusters.subcluster_id'), nullable=True)
    preview_path = Column(Text, nullable=True)
    source_state = Column(Text, nullable=True)
    tags_json = Column(Text, nullable=True)
    review_state = Column(Text, nullable=True)

class PhotoIdentityAssignment(Base):
    __tablename__ = 'photo_identity_assignments'
    __table_args__ = (
        Index('ix_photo_identity_assignment_photo', 'photo_id'),
        Index('ix_photo_identity_assignment_person', 'person_id'),
    )
    assignment_id = Column(Integer, primary_key=True)
    photo_id = Column(Integer, ForeignKey('photos.photo_id'), nullable=False)
    person_id = Column(Integer, ForeignKey('persons.person_id'), nullable=False)
    evidence_type = Column(Text, nullable=False)
    body_id = Column(Integer, ForeignKey('bodies.body_id'), nullable=True)
    face_id = Column(Integer, ForeignKey('faces.face_id'), nullable=True)
    assignment_method = Column(Text, nullable=False)
    authority = Column(Text, nullable=True, default="manual")

class EventLog(Base):
    __tablename__ = 'event_log'
    event_id = Column(Integer, primary_key=True)
    ts = Column(DateTime, nullable=False, default=datetime.utcnow)
    event_type = Column(Text, nullable=False)
    actor = Column(Text)
    target_type = Column(Text, nullable=False)
    target_id = Column(Integer, nullable=False)
    before_state = Column(Text)
    after_state = Column(Text)
    trigger_reason = Column(Text, nullable=False)
    batch_id = Column(Text)

class AppConfig(Base):
    __tablename__ = 'app_config'
    key = Column(String, primary_key=True)
    value = Column(Text, nullable=False)

class ModelVersion(Base):
    __tablename__ = 'model_versions'
    model_version_id = Column(Integer, primary_key=True)
    model_name = Column(Text)
    version_tag = Column(Text)
    dim = Column(Integer)
    activated_at = Column(DateTime)
    deprecated_at = Column(DateTime)


class BackgroundJob(Base):
    __tablename__ = 'background_jobs'
    job_id = Column(String, primary_key=True)
    job_type = Column(String, nullable=False)
    status = Column(String, nullable=False, default='pending')
    progress = Column(Float, nullable=False, default=0.0)
    payload_json = Column(Text, nullable=False, default='{}')
    error_message = Column(Text)
    request_id = Column(String)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    started_at = Column(DateTime)
    completed_at = Column(DateTime)


class SchemaVersion(Base):
    __tablename__ = 'schema_versions'
    version = Column(Integer, primary_key=True)
    applied_at = Column(DateTime, nullable=False, default=datetime.utcnow)
