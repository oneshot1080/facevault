import json
import numpy as np
from facevault.db.models import Face, Subcluster, Person, StagingItem, SubclusterMember
from facevault.core.uow import UnitOfWork
from facevault.core.threshold import compute_accept_threshold
from facevault.core.exemplars import cosine_distance, update_exemplars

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
            return
            
        elif best_distance <= review_thresh:
            # Uncertain -> Stage
            payload = {
                "face_id": face_id,
                "candidate_subcluster_id": best_subcluster.subcluster_id,
                "distance": best_distance
            }
            item = StagingItem(
                item_type="uncertain_face",
                payload_json=json.dumps(payload)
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
            return

    # No existing subcluster is close enough: create the first subcluster for
    # this newly observed identity. Person_{face_id} is an intentionally
    # provisional display name and remains editable from the UI.
    face_obj = uow.session.query(Face).filter_by(face_id=face_id).first()
    if face_obj is None:
        face_obj = Face(face_id=face_id, embedding_id=None)
        uow.session.add(face_obj)
        uow.session.flush()

    person = Person(display_name=f"Person_{face_id}", status="active")
    uow.session.add(person)
    uow.session.flush()
    subcluster = Subcluster(
        person_id=person.person_id,
        exemplar_face_ids=json.dumps([face_id]),
        centroid_vector=embedding.astype(np.float32).tobytes(),
        member_count=1,
        intra_mean=0.0,
        intra_std=0.0,
        status="active",
    )
    uow.session.add(subcluster)
    uow.session.flush()
    person.primary_subcluster_id = subcluster.subcluster_id
    uow.session.add(SubclusterMember(
        subcluster_id=subcluster.subcluster_id,
        face_id=face_id,
        distance_to_nearest_exemplar=0.0,
        assignment_method="auto",
    ))
    uow.event_log.add_log(
        event_type="new_subcluster_created",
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
            "person_id": person.person_id,
            "subcluster_id": subcluster.subcluster_id,
            "exemplar_face_ids": [face_id],
            "member_count": 1,
        },
    )
    return
