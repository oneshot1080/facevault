from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np

import facevault.core.event_types as event_types
from facevault.core.file_hash import sha256_file
from facevault.core.library_paths import to_extended_path
from facevault.core.uow import UnitOfWork
from facevault.db.models import Embedding, Face, ModelVersion, Person, Photo, Subcluster, SubclusterMember
from facevault.engine.face_engine import FaceEngine

# Ensure event types used by enrollment are recognized in event_log validation
if "person_enrolled" not in event_types.EVENT_TYPES:
    event_types.EVENT_TYPES = event_types.EVENT_TYPES | {"person_enrolled"}


class EnrollmentService:
    """Service to enroll persons using multi-angle anchor face samples."""

    def __init__(self, uow: UnitOfWork, face_engine: Optional[FaceEngine] = None) -> None:
        self.uow = uow
        self.face_engine = face_engine

    def enroll_person(
        self,
        name: str,
        sample_paths: Optional[list[str]] = None,
        face_ids: Optional[list[int]] = None,
        person_id: Optional[int] = None,
    ) -> dict:
        sample_paths = sample_paths or []
        face_ids = face_ids or []

        if not name and person_id is None:
            raise ValueError("Person name is required for new enrollment")

        if not sample_paths and not face_ids:
            raise ValueError("At least one sample path or face ID is required for enrollment")

        with self.uow:
            # 1. Resolve or create Person
            if person_id is not None:
                person = self.uow.session.get(Person, person_id)
                if person is None:
                    raise ValueError(f"Person with ID {person_id} not found")
                if name:
                    person.display_name = name
            else:
                existing = self.uow.session.query(Person).filter_by(display_name=name, status="active").first()
                if existing:
                    raise ValueError(f"Person with name '{name}' already exists")
                person = Person(display_name=name, status="active")
                self.uow.session.add(person)
                self.uow.session.flush()

            model_ver = self.uow.session.query(ModelVersion).filter_by(
                model_name="buffalo_l", version_tag="latest"
            ).first()
            if model_ver is None:
                model_ver = ModelVersion(
                    model_name="buffalo_l",
                    version_tag="latest",
                    dim=512,
                    activated_at=datetime.utcnow(),
                )
                self.uow.session.add(model_ver)
                self.uow.session.flush()

            enrolled_face_ids: list[int] = []
            enrolled_vectors: list[np.ndarray] = []

            # 2. Process existing face IDs
            for fid in face_ids:
                face = self.uow.session.get(Face, fid)
                if face and face.embedding_id:
                    emb = self.uow.session.get(Embedding, face.embedding_id)
                    if emb and emb.vector:
                        vec = np.frombuffer(emb.vector, dtype=np.float32)
                        norm = np.linalg.norm(vec)
                        if norm > 0:
                            enrolled_face_ids.append(face.face_id)
                            enrolled_vectors.append(vec / norm)

            # 3. Process external sample files
            if sample_paths and self.face_engine:
                dest_dir = Path.home() / ".facevault" / "samples" / str(person.person_id)
                to_extended_path(dest_dir).mkdir(parents=True, exist_ok=True)

                for sp in sample_paths:
                    src = Path(sp)
                    if not to_extended_path(src).is_file():
                        continue
                    dest = dest_dir / src.name
                    shutil.copy2(str(to_extended_path(src)), str(to_extended_path(dest)))

                    result = self.face_engine.analyze_image(str(dest))
                    if not result.has_face or result.embedding is None:
                        continue

                    photo = Photo(
                        file_path=str(dest),
                        file_hash=sha256_file(dest),
                        status="active",
                    )
                    self.uow.session.add(photo)
                    self.uow.session.flush()

                    vec = result.embedding.astype(np.float32)
                    norm = np.linalg.norm(vec)
                    if norm > 0:
                        vec /= norm

                    emb = Embedding(vector=vec.tobytes(), dim=512, model_version_id=model_ver.model_version_id)
                    self.uow.session.add(emb)
                    self.uow.session.flush()

                    x1, y1, x2, y2 = result.bbox or (0, 0, 0, 0)
                    face = Face(
                        photo_id=photo.photo_id,
                        bbox_x=float(x1),
                        bbox_y=float(y1),
                        bbox_w=float(x2 - x1),
                        bbox_h=float(y2 - y1),
                        detection_confidence=float(getattr(result, "det_score", 1.0) or 1.0),
                        quality_score=float(getattr(result, "quality_score", 1.0) or 1.0),
                        pose_yaw=float(getattr(result, "pose_yaw", 0.0) or 0.0),
                        pose_pitch=float(getattr(result, "pose_pitch", 0.0) or 0.0),
                        embedding_id=emb.embedding_id,
                        model_version_id=model_ver.model_version_id,
                    )
                    self.uow.session.add(face)
                    self.uow.session.flush()

                    enrolled_face_ids.append(face.face_id)
                    enrolled_vectors.append(vec)

            if not enrolled_face_ids:
                raise ValueError("No valid faces could be extracted or found from the provided samples")

            # 4. Compute centroid vector
            stacked = np.stack(enrolled_vectors, axis=0)
            centroid = np.mean(stacked, axis=0)
            c_norm = np.linalg.norm(centroid)
            if c_norm > 0:
                centroid /= c_norm

            # 5. Create or update Primary Subcluster
            subcluster = None
            if person.primary_subcluster_id:
                subcluster = self.uow.session.get(Subcluster, person.primary_subcluster_id)

            if subcluster is None:
                subcluster = Subcluster(
                    person_id=person.person_id,
                    exemplar_face_ids=json.dumps(enrolled_face_ids),
                    centroid_vector=centroid.astype(np.float32).tobytes(),
                    member_count=len(enrolled_face_ids),
                    intra_mean=0.0,
                    intra_std=0.0,
                    status="active",
                )
                self.uow.session.add(subcluster)
                self.uow.session.flush()
                person.primary_subcluster_id = subcluster.subcluster_id
            else:
                existing_fids = list(json.loads(subcluster.exemplar_face_ids or "[]"))
                combined_fids = list(dict.fromkeys(existing_fids + enrolled_face_ids))
                all_vectors = list(enrolled_vectors)
                for efid in existing_fids:
                    if efid not in enrolled_face_ids:
                        eface = self.uow.session.get(Face, efid)
                        if eface and eface.embedding_id:
                            eemb = self.uow.session.get(Embedding, eface.embedding_id)
                            if eemb and eemb.vector:
                                evec = np.frombuffer(eemb.vector, dtype=np.float32)
                                enorm = np.linalg.norm(evec)
                                if enorm > 0:
                                    all_vectors.append(evec / enorm)
                if all_vectors:
                    centroid = np.mean(np.stack(all_vectors, axis=0), axis=0)
                    c_norm = np.linalg.norm(centroid)
                    if c_norm > 0:
                        centroid /= c_norm

                subcluster.exemplar_face_ids = json.dumps(combined_fids)
                subcluster.centroid_vector = centroid.astype(np.float32).tobytes()
                subcluster.member_count = len(combined_fids)

            # Ensure members are added to SubclusterMember
            for fid in enrolled_face_ids:
                existing_member = self.uow.session.query(SubclusterMember).filter_by(
                    subcluster_id=subcluster.subcluster_id, face_id=fid
                ).first()
                if not existing_member:
                    self.uow.session.add(SubclusterMember(
                        subcluster_id=subcluster.subcluster_id,
                        face_id=fid,
                        distance_to_nearest_exemplar=0.0,
                        assignment_method="anchor_enrollment",
                    ))

            self.uow.event_log.add_log(
                event_type="person_enrolled",
                actor="user",
                target_type="person",
                target_id=person.person_id,
                trigger_reason={"samples_count": len(enrolled_face_ids)},
                after_state={
                    "person_id": person.person_id,
                    "display_name": person.display_name,
                    "primary_subcluster_id": subcluster.subcluster_id,
                    "exemplar_count": len(enrolled_face_ids),
                },
            )
            self.uow.commit()

            return {
                "person_id": person.person_id,
                "display_name": person.display_name,
                "samples_enrolled": len(enrolled_face_ids),
                "primary_subcluster_id": subcluster.subcluster_id,
                "exemplar_face_ids": enrolled_face_ids,
            }
