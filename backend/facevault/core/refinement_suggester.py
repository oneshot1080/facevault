# facevault/core/refinement_suggester.py
import json
from facevault.db.models import SubclusterMember, Subcluster, StagingItem
from facevault.core.uow import UnitOfWork

def process_refinement_suggestions(uow: UnitOfWork, proposed_clusters: list[set[int]]):
    for cluster in proposed_clusters:
        if len(cluster) < 2:
            continue
            
        # Find subclusters & persons of the members
        memberships = uow.session.query(SubclusterMember).filter(SubclusterMember.face_id.in_(list(cluster))).all()
        
        subcluster_ids = {m.subcluster_id for m in memberships}
        subcluster_objs = uow.session.query(Subcluster).filter(Subcluster.subcluster_id.in_(list(subcluster_ids))).all()
        
        person_ids = {sub.person_id for sub in subcluster_objs if sub.person_id is not None}
        
        if len(person_ids) > 1:
            # Different persons in one cluster -> Suggest person merge
            p_list = list(person_ids)
            payload = {
                "person_id_1": p_list[0],
                "person_id_2": p_list[1]
            }
            # Avoid duplicate suggestions
            exists = uow.session.query(StagingItem).filter_by(item_type="suggested_person_merge").all()
            already_suggested = False
            for item in exists:
                ex_payload = json.loads(item.payload_json)
                if (ex_payload.get("person_id_1") == payload["person_id_1"] and ex_payload.get("person_id_2") == payload["person_id_2"]) or \
                   (ex_payload.get("person_id_1") == payload["person_id_2"] and ex_payload.get("person_id_2") == payload["person_id_1"]):
                    already_suggested = True
                    break
                    
            if not already_suggested:
                staging_item = StagingItem(
                    item_type="suggested_person_merge",
                    payload_json=json.dumps(payload)
                )
                uow.session.add(staging_item)
