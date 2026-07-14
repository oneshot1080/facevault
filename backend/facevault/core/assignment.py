import json
import numpy as np
from facevault.db.models import Subcluster, Person, StagingItem, SubclusterMember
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
                    best_subcluster.intra_mean = float(np.mean([cosine_distance(x, y) for x in updated_exs for y in updated_exs if not np.array_equal(x, y)])) if len(updated_exs) > 1 else 0.0
                    best_subcluster.intra_std = float(np.std([cosine_distance(x, y) for x in updated_exs for y in updated_exs if not np.array_equal(x, y)])) if len(updated_exs) > 1 else 0.0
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

    # Create staging item instead of new person immediately
    from facevault.db.models import Face
    face_obj = uow.session.query(Face).filter_by(face_id=face_id).first()
    payload = {
        "face_id": face_id,
        "photo_id": face_obj.photo_id if face_obj else None,
        "distance": float(best_distance) if best_subcluster else 1.0,
        "status": "unmatched"
    }
    item = StagingItem(
        item_type="unmatched_face",
        payload_json=json.dumps(payload)
    )
    uow.session.add(item)
    
    uow.event_log.add_log(
        event_type="face_unmatched_staged",
        actor="system",
        target_type="face",
        target_id=face_id,
        trigger_reason={
            "reason": "no_matching_subcluster_staged",
            "distance": float(best_distance) if best_subcluster else 1.0
        }
    )
