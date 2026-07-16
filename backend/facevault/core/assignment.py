import json
from dataclasses import dataclass

import numpy as np
from facevault.db.models import Face, Subcluster, StagingItem, SubclusterMember
from facevault.core.uow import UnitOfWork
from facevault.core.threshold import compute_accept_threshold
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
    
    # 1. Search for nearest exemplar among candidates
    for sub, exemplars in subclusters_with_exemplars:
        for ex in exemplars:
            dist = cosine_distance(embedding, ex)
            if dist < best_distance:
                best_distance = dist
                best_subcluster = sub
                
    if best_subcluster is not None:
        accept_thresh = compute_accept_threshold(
            best_subcluster.member_count,
            best_subcluster.intra_mean or 0.32,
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
            current_ex_bytes = uow.session.query(Subcluster).filter_by(subcluster_id=best_subcluster.subcluster_id).first()
            # We need to rebuild list of vectors from list of exemplars (using update_exemplars)
            # Find the actual exemplar vectors mapping to best_subcluster
            for sub_obj, exemplars_list in subclusters_with_exemplars:
                if sub_obj.subcluster_id == best_subcluster.subcluster_id:
                    updated_exs = update_exemplars(exemplars_list, embedding)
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
                staged=False,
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
            group.intra_mean or 0.32,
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
