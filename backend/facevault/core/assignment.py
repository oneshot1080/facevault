import json
from dataclasses import dataclass

import numpy as np
from facevault.db.models import Face, Subcluster, StagingItem, SubclusterMember
from facevault.core.uow import UnitOfWork
from facevault.core.threshold import DEFAULT_THRESHOLD, compute_accept_threshold
from facevault.core.exemplars import cosine_distance, update_exemplars


@dataclass(frozen=True)
class AssignmentResult:
    person_id: int | None
    subcluster_id: int
    staged: bool


def assign_face_to_subclusters(
    uow: UnitOfWork,
    face_id: int,
    embedding: np.ndarray,
    subclusters_with_exemplars: list[tuple[Subcluster, list[np.ndarray]]],
    review_margin: float = 0.08,
    k: float = 1.5
):
    best_subcluster = None
    best_distance = 1.0
    
    # 1. Search for nearest exemplar among candidates using vectorized BLAS
    all_vectors = []
    subcluster_refs = []
    for sub, exemplars in subclusters_with_exemplars:
        for ex in exemplars:
            all_vectors.append(ex)
            subcluster_refs.append(sub)

    if all_vectors:
        matrix = np.vstack(all_vectors)
        norm_matrix = np.linalg.norm(matrix, axis=1, keepdims=True)
        norm_emb = np.linalg.norm(embedding)
        if norm_emb > 0:
            normalized_matrix = np.where(norm_matrix > 0, matrix / norm_matrix, 0.0)
            normalized_emb = embedding / norm_emb
            sims = np.dot(normalized_matrix, normalized_emb)
            distances = 1.0 - sims
            min_idx = int(np.argmin(distances))
            best_distance = float(distances[min_idx])
            best_subcluster = subcluster_refs[min_idx]
                
    if best_subcluster is not None:
        accept_thresh = compute_accept_threshold(
            best_subcluster.member_count,
            best_subcluster.intra_mean or DEFAULT_THRESHOLD,
            best_subcluster.intra_std or 0.0,
            k=k
        )
        review_thresh = accept_thresh + review_margin
        
        if best_distance <= accept_thresh:
            # Auto-assign
            member = SubclusterMember(
                subcluster_id=best_subcluster.subcluster_id,
                face_id=face_id,
                distance_to_nearest_exemplar=best_distance,
                assignment_method="auto"
            )
            uow.session.add(member)
            
            # Update subcluster exemplars
            for sub_obj, exemplars_list in subclusters_with_exemplars:
                if sub_obj.subcluster_id == best_subcluster.subcluster_id:
                    current_ids = json.loads(best_subcluster.exemplar_face_ids or "[]")
                    from facevault.core.exemplars import update_exemplar_pairs
                    if len(current_ids) == len(exemplars_list):
                        pairs = list(zip(current_ids, exemplars_list))
                        updated_pairs = update_exemplar_pairs(pairs, face_id, embedding, max_exemplars=16)
                        best_subcluster.exemplar_face_ids = json.dumps([p[0] for p in updated_pairs])
                        updated_exs = [p[1] for p in updated_pairs]
                    else:
                        updated_exs = update_exemplars(exemplars_list, embedding, max_exemplars=16)
                        if face_id not in current_ids:
                            best_subcluster.exemplar_face_ids = json.dumps((current_ids + [face_id])[:16])

                    # Write updated stats
                    best_subcluster.member_count += 1
                    distances = [
                        cosine_distance(x, y)
                        for x in updated_exs
                        for y in updated_exs
                        if not np.array_equal(x, y)
                    ]
                    best_subcluster.intra_mean = float(np.mean(distances)) if distances else 0.0
                    best_subcluster.intra_std = float(np.std(distances)) if distances else 0.0
                    break
                    
            uow.event_log.add_log(
                event_type="auto_assign_face",
                actor="system",
                target_type="face",
                target_id=face_id,
                trigger_reason={
                    "algorithm": "online_assignment",
                    "distance_to_nearest_exemplar": best_distance,
                    "accept_threshold_used": accept_thresh
                }
            )
            return AssignmentResult(
                person_id=best_subcluster.person_id,
                subcluster_id=best_subcluster.subcluster_id,
                staged=best_subcluster.person_id is None,
            )
            
        elif best_distance <= review_thresh:
            # Uncertain -> Stage
            payload = {
                "face_id": face_id,
                "candidate_subcluster_id": best_subcluster.subcluster_id,
                "distance": best_distance
            }
            item = StagingItem(
                item_type="uncertain_face",
                payload_json=json.dumps(payload),
                photo_id=uow.session.get(Face, face_id).photo_id,
                representative_face_id=face_id,
                subcluster_id=best_subcluster.subcluster_id,
                review_state="open",
            )
            uow.session.add(item)
            
            uow.event_log.add_log(
                event_type="face_low_quality_staged",
                actor="system",
                target_type="face",
                target_id=face_id,
                trigger_reason={
                    "reason": "uncertain_face_review_margin",
                    "distance": best_distance,
                    "threshold": accept_thresh
                }
            )
            return AssignmentResult(
                person_id=None,
                subcluster_id=best_subcluster.subcluster_id,
                staged=True,
            )

    unidentified_groups = (
        uow.session.query(Subcluster)
        .filter(Subcluster.person_id.is_(None), Subcluster.status == "unidentified")
        .all()
    )
    matching_group = None
    matching_distance = 1.0
    for group in unidentified_groups:
        if not group.centroid_vector:
            continue
        group_embedding = np.frombuffer(group.centroid_vector, dtype=np.float32)
        if group_embedding.size != embedding.size:
            continue
        distance = cosine_distance(embedding, group_embedding)
        threshold = compute_accept_threshold(
            group.member_count,
            group.intra_mean or DEFAULT_THRESHOLD,
            group.intra_std or 0.0,
            k=k,
        )
        if distance <= threshold and distance < matching_distance:
            matching_group = group
            matching_distance = distance

    if matching_group is not None:
        exemplar_face_ids = json.loads(matching_group.exemplar_face_ids or "[]")
        exemplar_face_ids.append(face_id)
        matching_group.exemplar_face_ids = json.dumps(exemplar_face_ids)
        matching_group.member_count += 1
        uow.session.add(SubclusterMember(
            subcluster_id=matching_group.subcluster_id,
            face_id=face_id,
            distance_to_nearest_exemplar=matching_distance,
            assignment_method="unidentified_group",
        ))
        uow.event_log.add_log(
            event_type="unidentified_group_extended",
            actor="system",
            target_type="subcluster",
            target_id=matching_group.subcluster_id,
            trigger_reason={
                "algorithm": "online_assignment",
                "reason": "matches_unidentified_group",
                "distance_to_nearest_exemplar": matching_distance,
            },
        )
        return AssignmentResult(
            person_id=None,
            subcluster_id=matching_group.subcluster_id,
            staged=True,
        )

    # A face with no confirmed match is staged in an identity-less group. A
    # person is only created after the user resolves the group from Staging.
    subcluster = Subcluster(
        person_id=None,
        exemplar_face_ids=json.dumps([face_id]),
        centroid_vector=embedding.astype(np.float32).tobytes(),
        member_count=1,
        intra_mean=0.0,
        intra_std=0.0,
        status="unidentified",
    )
    uow.session.add(subcluster)
    uow.session.flush()
    uow.session.add(SubclusterMember(
        subcluster_id=subcluster.subcluster_id,
        face_id=face_id,
        distance_to_nearest_exemplar=0.0,
        assignment_method="auto",
    ))
    staged_face = uow.session.get(Face, face_id)
    uow.session.add(StagingItem(
        item_type="unidentified_group",
        payload_json=json.dumps({
            "subcluster_id": subcluster.subcluster_id,
            "face_id": face_id,
        }),
        photo_id=staged_face.photo_id if staged_face is not None else None,
        representative_face_id=face_id,
        subcluster_id=subcluster.subcluster_id,
        review_state="open",
    ))
    uow.event_log.add_log(
        event_type="unidentified_group_created",
        actor="system",
        target_type="subcluster",
        target_id=subcluster.subcluster_id,
        trigger_reason={
            "algorithm": "online_assignment",
            "reason": "no_matching_subcluster",
            "distance_to_nearest_exemplar": float(best_distance) if best_subcluster else 1.0,
            "accept_threshold_used": None,
        },
        after_state={
            "subcluster_id": subcluster.subcluster_id,
            "exemplar_face_ids": [face_id],
            "member_count": 1,
        },
    )
    return AssignmentResult(person_id=None, subcluster_id=subcluster.subcluster_id, staged=True)


def assign_face_to_person_subclusters(
    session,
    person,
    face: Face,
    embedding: np.ndarray,
    max_exemplars: int = 16,
    split_threshold: float = 0.44,
) -> Subcluster:
    """Assigns a face to the best matching subcluster of a person.

    If the nearest distance to any existing subcluster's exemplars exceeds `split_threshold`,
    a new subcluster is automatically created for this person to preserve multi-modal diversity
    (different poses, lighting, accessories, expressions) without corrupting intra-cluster variance.
    """
    from facevault.core.exemplars import update_exemplar_pairs

    subclusters = (
        session.query(Subcluster)
        .filter_by(person_id=person.person_id, status="active")
        .all()
    )
    if not subclusters:
        new_sub = Subcluster(
            person_id=person.person_id,
            exemplar_face_ids=json.dumps([face.face_id]),
            centroid_vector=embedding.astype(np.float32).tobytes(),
            member_count=1,
            intra_mean=0.0,
            intra_std=0.0,
            status="active",
        )
        session.add(new_sub)
        session.flush()
        if person.primary_subcluster_id is None:
            person.primary_subcluster_id = new_sub.subcluster_id
        session.add(SubclusterMember(
            subcluster_id=new_sub.subcluster_id,
            face_id=face.face_id,
            distance_to_nearest_exemplar=0.0,
            assignment_method="manual",
        ))
        return new_sub

    all_face_ids = set()
    sub_id_map = []
    for sub in subclusters:
        try:
            ids = json.loads(sub.exemplar_face_ids or "[]")
        except Exception:
            ids = []
        sub_id_map.append((sub, ids))
        all_face_ids.update(ids)

    face_vec_map: dict[int, np.ndarray] = {}
    if all_face_ids:
        from facevault.db.models import Embedding
        rows = (
            session.query(Face.face_id, Embedding.vector)
            .join(Embedding, Face.embedding_id == Embedding.embedding_id)
            .filter(Face.face_id.in_(all_face_ids))
            .all()
        )
        for fid, vbytes in rows:
            if vbytes:
                face_vec_map[fid] = np.frombuffer(vbytes, dtype=np.float32)

    best_sub = None
    best_dist = 1.0
    best_pairs: list[tuple[int, np.ndarray]] = []

    for sub, ids in sub_id_map:
        pairs = [(fid, face_vec_map[fid]) for fid in ids if fid in face_vec_map]
        if pairs:
            min_d = min(cosine_distance(embedding, vec) for _, vec in pairs)
        elif sub.centroid_vector:
            c_vec = np.frombuffer(sub.centroid_vector, dtype=np.float32)
            min_d = cosine_distance(embedding, c_vec)
        else:
            min_d = 1.0

        if min_d < best_dist:
            best_dist = min_d
            best_sub = sub
            best_pairs = pairs

    if best_sub is None or best_dist > split_threshold:
        # Appearance is distinct enough to warrant a separate subcluster for this person
        new_sub = Subcluster(
            person_id=person.person_id,
            exemplar_face_ids=json.dumps([face.face_id]),
            centroid_vector=embedding.astype(np.float32).tobytes(),
            member_count=1,
            intra_mean=0.0,
            intra_std=0.0,
            status="active",
        )
        session.add(new_sub)
        session.flush()
        session.add(SubclusterMember(
            subcluster_id=new_sub.subcluster_id,
            face_id=face.face_id,
            distance_to_nearest_exemplar=0.0,
            assignment_method="manual",
        ))
        return new_sub

    # Fits closely into existing best_sub: add membership and update exemplars
    existing_member = session.query(SubclusterMember).filter_by(
        subcluster_id=best_sub.subcluster_id, face_id=face.face_id
    ).first()
    if existing_member is None:
        session.add(SubclusterMember(
            subcluster_id=best_sub.subcluster_id,
            face_id=face.face_id,
            distance_to_nearest_exemplar=best_dist,
            assignment_method="manual",
        ))
        best_sub.member_count = (best_sub.member_count or 0) + 1

    updated_pairs = update_exemplar_pairs(best_pairs, face.face_id, embedding, max_exemplars=max_exemplars)
    updated_ids = [p[0] for p in updated_pairs]
    updated_vecs = [p[1] for p in updated_pairs]

    distances = [
        cosine_distance(left, right)
        for left in updated_vecs
        for right in updated_vecs
        if not np.array_equal(left, right)
    ]
    best_sub.intra_mean = float(np.mean(distances)) if distances else 0.0
    best_sub.intra_std = float(np.std(distances)) if distances else 0.0
    best_sub.exemplar_face_ids = json.dumps(updated_ids)
    if best_sub.centroid_vector:
        old_c = np.frombuffer(best_sub.centroid_vector, dtype=np.float32)
        new_c = old_c * 0.9 + embedding * 0.1
        norm = float(np.linalg.norm(new_c))
        if norm > 0:
            best_sub.centroid_vector = (new_c / norm).astype(np.float32).tobytes()
    return best_sub
