import numpy as np


def run_hdbscan_refinement(face_embeddings: dict[int, np.ndarray]) -> list[set[int]]:
    if len(face_embeddings) < 2:
        return []

    face_ids = list(face_embeddings.keys())
    X = np.array([face_embeddings[fid] for fid in face_ids], dtype=np.float32)

    # Normalize vectors for cosine-distance metric proxy (Euclidean distance on normalized vectors)
    norms = np.linalg.norm(X, axis=1, keepdims=True)
    norms[norms == 0] = 1e-10
    X_normalized = X / norms

    # Fast check for 2 items
    if len(face_ids) == 2 and np.linalg.norm(X_normalized[0] - X_normalized[1]) <= 0.3:
        return [set(face_ids)]

    # Lightweight pure-NumPy DBSCAN clustering on unit sphere (eps=0.3 corresponds to close face matches)
    # This completely eliminates heavyweight sklearn & scipy runtime dependencies.
    n = len(face_ids)
    dot = np.dot(X_normalized, X_normalized.T)
    dot = np.clip(dot, -1.0, 1.0)
    dist = np.sqrt(np.maximum(0.0, 2.0 - 2.0 * dot))
    adj = dist <= 0.3
    np.fill_diagonal(adj, False)

    labels = np.full(n, -1, dtype=int)
    visited = np.zeros(n, dtype=bool)
    current_label = 0

    for i in range(n):
        if visited[i]:
            continue
        visited[i] = True
        neighbors = np.where(adj[i])[0]
        if len(neighbors) == 0:
            labels[i] = -1
            continue

        component = [i]
        queue = list(neighbors)
        for q in queue:
            visited[q] = True
        while queue:
            curr = queue.pop(0)
            component.append(curr)
            curr_neighbors = np.where(adj[curr])[0]
            for nb in curr_neighbors:
                if not visited[nb]:
                    visited[nb] = True
                    queue.append(nb)
        for idx in component:
            labels[idx] = current_label
        current_label += 1

    clusters = {}
    for fid, label in zip(face_ids, labels):
        if label == -1:
            # Noise points are returned as singleton sets
            clusters[f"noise_{fid}"] = {fid}
        else:
            if label not in clusters:
                clusters[label] = set()
            clusters[label].add(fid)

    return list(clusters.values())
