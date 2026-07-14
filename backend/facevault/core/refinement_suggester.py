# facevault/core/refinement_suggester.py
import json
from facevault.db.models import SubclusterMember, Subcluster, StagingItem
from facevault.core.uow import UnitOfWork


def _add_split_suggestion_if_missing(uow: UnitOfWork, payload: dict) -> None:
    """Stage one unresolved, canonical split suggestion for a subcluster."""
    expected = json.dumps(payload, sort_keys=True)
    existing = (
        uow.session.query(StagingItem)
        .filter_by(item_type="suggested_split", resolution=None)
        .all()
    )
    for item in existing:
        try:
            if json.dumps(json.loads(item.payload_json), sort_keys=True) == expected:
                return
        except json.JSONDecodeError:
            continue
    uow.session.add(StagingItem(item_type="suggested_split", payload_json=expected))


def process_refinement_suggestions(uow: UnitOfWork, proposed_clusters: list[set[int]]):
    clusters_by_source: dict[tuple[int, int], list[list[int]]] = {}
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

        memberships_by_source: dict[tuple[int, int], list[int]] = {}
        for membership in memberships:
            subcluster = uow.session.get(Subcluster, membership.subcluster_id)
            if subcluster is None or subcluster.person_id is None:
                continue
            memberships_by_source.setdefault(
                (subcluster.person_id, subcluster.subcluster_id), []
            ).append(membership.face_id)
        for source, face_ids in memberships_by_source.items():
            clusters_by_source.setdefault(source, []).append(sorted(face_ids))

    for (person_id, source_subcluster_id), proposed_parts in clusters_by_source.items():
        distinct_parts = sorted({tuple(part) for part in proposed_parts if len(part) >= 2})
        if len(distinct_parts) < 2:
            continue
        _add_split_suggestion_if_missing(uow, {
            "person_id": person_id,
            "source_subcluster_id": source_subcluster_id,
            "proposed_clusters": [list(part) for part in distinct_parts],
        })
