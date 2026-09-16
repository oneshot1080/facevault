"""Recalculate quality scores and exemplar sets for existing FaceVault database.

Upgrades existing data to:
1. New absolute face scale quality metric (giving 4K/high-res faces full credit).
2. New 16-exemplar hypersphere dispersion algorithm with Slot 0 centroid anchor protection.
3. Accurate subcluster centroid vectors and intra-cluster variance stats.
"""

import json
import shutil
import sqlite3
import sys
from pathlib import Path

import numpy as np

from facevault.core.exemplars import (
    cosine_distance,
    set_dispersion_score,
    update_exemplar_pairs,
)


def compute_absolute_scale_score(bbox_w: float, bbox_h: float) -> float:
    effective_side = float(np.sqrt(bbox_w * bbox_h))
    if effective_side >= 256.0:
        return 1.0
    elif effective_side >= 112.0:
        return 0.6 + 0.4 * ((effective_side - 112.0) / (256.0 - 112.0))
    elif effective_side >= 48.0:
        return 0.2 + 0.4 * ((effective_side - 48.0) / (112.0 - 48.0))
    return 0.0


def compute_pose_score(yaw: float | None, pitch: float | None) -> float:
    if yaw is not None and pitch is not None:
        pose_dev = float(np.sqrt(yaw**2 + pitch**2))
        return max(0.0, 1.0 - (pose_dev / 45.0))
    return 0.5  # Neutral default for legacy data missing pose


def recalculate_database(db_path: Path) -> dict:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    # 1. Create a safe backup before any modifications
    backup_path = db_path.with_suffix(".db.bak_before_recalc")
    shutil.copy2(db_path, backup_path)
    print(f"Safety backup created at: {backup_path}")

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()

    # 2. Update quality_score for faces
    print("Recalculating face quality scores...")
    faces = cur.execute(
        "SELECT face_id, bbox_w, bbox_h, pose_yaw, pose_pitch, quality_score FROM faces"
    ).fetchall()

    faces_updated = 0
    for face_id, bbox_w, bbox_h, yaw, pitch, old_q in faces:
        bw = float(bbox_w or 100.0)
        bh = float(bbox_h or 100.0)
        new_scale = compute_absolute_scale_score(bw, bh)
        pose_score = compute_pose_score(yaw, pitch)

        # For blur: if old_q is present and != 1.0, infer blur score component, else assume sharp (0.8)
        if old_q is not None and 0.0 < old_q < 1.0:
            inferred_blur = max(0.0, min(1.0, (old_q - 0.3 * pose_score) / 0.5))
        else:
            inferred_blur = 0.85

        new_q = float(np.clip(0.2 * new_scale + 0.5 * inferred_blur + 0.3 * pose_score, 0.0, 1.0))
        cur.execute("UPDATE faces SET quality_score = ? WHERE face_id = ?", (new_q, face_id))
        faces_updated += 1

    # 3. Recalculate exemplars and centroids for all subclusters
    print("Recalculating subclusters with 16-exemplar hypersphere dispersion...")
    subclusters = cur.execute(
        "SELECT subcluster_id, person_id, member_count, exemplar_face_ids FROM subclusters"
    ).fetchall()

    subclusters_updated = 0
    expanded_to_16 = 0

    for sub_id, person_id, member_count, old_ex_json in subclusters:
        # Load all member faces and their embeddings
        members = cur.execute(
            """
            SELECT sm.face_id, e.vector, f.quality_score
            FROM subcluster_members sm
            JOIN faces f ON sm.face_id = f.face_id
            JOIN embeddings e ON f.embedding_id = e.embedding_id
            WHERE sm.subcluster_id = ?
            """,
            (sub_id,),
        ).fetchall()

        if not members:
            continue

        member_records = []
        for fid, vec_blob, q_score in members:
            vec = np.frombuffer(vec_blob, dtype=np.float32)
            norm = np.linalg.norm(vec)
            if norm > 0:
                vec = vec / norm
            member_records.append((fid, vec, float(q_score or 0.8)))

        # 1. Compute true cluster centroid
        all_vecs = np.array([m[1] for m in member_records], dtype=np.float32)
        raw_centroid = np.mean(all_vecs, axis=0)
        norm_c = np.linalg.norm(raw_centroid)
        centroid = (raw_centroid / norm_c) if norm_c > 0 else raw_centroid

        # 2. Identify Slot 0 Centroid Anchor: face closest to centroid, breaking ties by quality
        def anchor_key(m):
            dist_to_c = cosine_distance(m[1], centroid)
            return (dist_to_c, -m[2])

        anchor = min(member_records, key=anchor_key)
        exemplar_pairs = [(anchor[0], anchor[1])]

        # 3. Incrementally select diverse exemplars up to 16
        for m in member_records:
            if m[0] == anchor[0]:
                continue
            exemplar_pairs = update_exemplar_pairs(
                exemplar_pairs, m[0], m[1], max_exemplars=16, preserve_anchor=True
            )

        new_ex_ids = [p[0] for p in exemplar_pairs]
        if len(new_ex_ids) > 8:
            expanded_to_16 += 1

        # 4. Calculate intra-cluster distances among exemplars
        ex_vecs = [p[1] for p in exemplar_pairs]
        if len(ex_vecs) > 1:
            dists = [
                cosine_distance(ex_vecs[i], ex_vecs[j])
                for i in range(len(ex_vecs))
                for j in range(i + 1, len(ex_vecs))
            ]
            intra_mean = float(np.mean(dists))
            intra_std = float(np.std(dists))
        else:
            intra_mean = 0.0
            intra_std = 0.0

        cur.execute(
            """
            UPDATE subclusters
            SET exemplar_face_ids = ?,
                centroid_vector = ?,
                intra_mean = ?,
                intra_std = ?,
                member_count = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE subcluster_id = ?
            """,
            (
                json.dumps(new_ex_ids),
                centroid.tobytes(),
                intra_mean,
                intra_std,
                len(member_records),
                sub_id,
            ),
        )
        subclusters_updated += 1

    conn.commit()
    conn.close()

    return {
        "faces_updated": faces_updated,
        "subclusters_updated": subclusters_updated,
        "expanded_to_16": expanded_to_16,
        "backup_path": str(backup_path),
    }


if __name__ == "__main__":
    db = Path.home() / ".facevault" / "facevault.db"
    print(f"Starting database recalculation for: {db}")
    res = recalculate_database(db)
    print("\n=== RECALCULATION COMPLETE ===")
    print(f"- Faces updated: {res['faces_updated']}")
    print(f"- Subclusters updated: {res['subclusters_updated']}")
    print(f"- Subclusters expanded to >8 exemplars: {res['expanded_to_16']}")
    print(f"- Safety backup: {res['backup_path']}")
