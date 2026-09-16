import numpy as np


def cosine_distance(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na == 0 or nb == 0:
        return 1.0
    return float(1.0 - np.dot(a, b) / (na * nb))


def diversity_gain(vec: np.ndarray, set_of_vecs: list[np.ndarray]) -> float:
    # Compute mean distance to other vectors in the set
    if not set_of_vecs:
        return 1.0
    return float(np.mean([cosine_distance(vec, other) for other in set_of_vecs]))


def set_dispersion_score(vecs: list[np.ndarray]) -> float:
    """Calculate geometric dispersion on the hypersphere.
    
    Combines mean pairwise distance (global spread) and minimum pairwise distance
    (penalizing redundant/collinear vector pairs).
    """
    n = len(vecs)
    if n <= 1:
        return 0.0
    dists = []
    for i in range(n):
        for j in range(i + 1, n):
            dists.append(cosine_distance(vecs[i], vecs[j]))
    if not dists:
        return 0.0
    mean_dist = float(np.mean(dists))
    min_dist = float(np.min(dists))
    return float(mean_dist + 0.5 * min_dist)


def update_exemplar_pairs(
    pairs: list[tuple[int, np.ndarray]],
    new_id: int,
    new_vec: np.ndarray,
    max_exemplars: int = 16,
    preserve_anchor: bool = True,
) -> list[tuple[int, np.ndarray]]:
    """Update a list of (face_id, vector) exemplar pairs maximizing geometric diversity.

    - Slot 0 is protected as the canonical centroid anchor when preserve_anchor=True.
    - Eviction identifies the candidate whose removal maximizes spherical dispersion,
      prioritizing the elimination of redundant duplicates.
    """
    if any(p[0] == new_id for p in pairs if new_id > 0):
        return pairs

    if len(pairs) < max_exemplars:
        return pairs + [(new_id, new_vec)]

    best_set = list(pairs)
    vecs = [p[1] for p in pairs]
    best_score = set_dispersion_score(vecs)

    start_idx = 1 if (preserve_anchor and len(pairs) > 1) else 0
    for i in range(start_idx, len(pairs)):
        temp_set = list(pairs)
        temp_set[i] = (new_id, new_vec)
        temp_vecs = [p[1] for p in temp_set]
        temp_score = set_dispersion_score(temp_vecs)
        if temp_score > best_score:
            best_score = temp_score
            best_set = temp_set

    return best_set


def update_exemplars(
    exemplars: list[np.ndarray],
    new_vec: np.ndarray,
    max_exemplars: int = 16,
    preserve_anchor: bool = True,
) -> list[np.ndarray]:
    pairs = [(idx, v) for idx, v in enumerate(exemplars)]
    updated = update_exemplar_pairs(
        pairs, -1, new_vec, max_exemplars=max_exemplars, preserve_anchor=preserve_anchor
    )
    return [p[1] for p in updated]
