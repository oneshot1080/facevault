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

def update_exemplars(exemplars: list[np.ndarray], new_vec: np.ndarray, max_exemplars: int = 8) -> list[np.ndarray]:
    if len(exemplars) < max_exemplars:
        return exemplars + [new_vec]
    
    # Evaluate replacing each current exemplar
    best_set = list(exemplars)
    best_diversity = np.mean([diversity_gain(x, [y for y in exemplars if not np.array_equal(x, y)]) for x in exemplars])
    
    for i in range(len(exemplars)):
        temp_set = list(exemplars)
        temp_set[i] = new_vec
        
        # Calculate overall diversity of the temp set
        temp_diversity = np.mean([diversity_gain(x, [y for y in temp_set if not np.array_equal(x, y)]) for x in temp_set])
        if temp_diversity > best_diversity:
            best_diversity = temp_diversity
            best_set = temp_set
            
    return best_set
