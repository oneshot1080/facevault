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


def update_exemplar_pairs(
    pairs: list[tuple[int, np.ndarray]],
    new_id: int,
    new_vec: np.ndarray,
    max_exemplars: int = 16,
) -> list[tuple[int, np.ndarray]]:
    """Update a list of (face_id, vector) exemplar pairs maximizing geometric diversity.

    If the exemplar capacity is reached, replaces the candidate that contributes least
    to the overall pairwise diversity of the exemplar set.
    """
    if any(p[0] == new_id for p in pairs if new_id > 0):
        return pairs

    if len(pairs) < max_exemplars:
        return pairs + [(new_id, new_vec)]

    best_set = list(pairs)
    vecs = [p[1] for p in pairs]
    best_diversity = float(np.mean([
        diversity_gain(x, [y for y in vecs if not np.array_equal(x, y)])
        for x in vecs
    ])) if len(vecs) > 1 else 0.0

    for i in range(len(pairs)):
        temp_set = list(pairs)
        temp_set[i] = (new_id, new_vec)
        temp_vecs = [p[1] for p in temp_set]
        temp_diversity = float(np.mean([
            diversity_gain(x, [y for y in temp_vecs if not np.array_equal(x, y)])
            for x in temp_vecs
        ]))
        if temp_diversity > best_diversity:
            best_diversity = temp_diversity
            best_set = temp_set

    return best_set


def update_exemplars(
    exemplars: list[np.ndarray],
    new_vec: np.ndarray,
    max_exemplars: int = 16,
) -> list[np.ndarray]:
    pairs = [(idx, v) for idx, v in enumerate(exemplars)]
    updated = update_exemplar_pairs(pairs, -1, new_vec, max_exemplars=max_exemplars)
    return [p[1] for p in updated]
