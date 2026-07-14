import numpy as np

def run_hdbscan_refinement(face_embeddings: dict[int, np.ndarray]) -> list[set[int]]:
    if len(face_embeddings) < 2:
        return []
        
    face_ids = list(face_embeddings.keys())
    X = np.array([face_embeddings[fid] for fid in face_ids])
    
    # Normalize vectors for cosine-distance metric proxy (Euclidean distance on normalized vectors)
    norms = np.linalg.norm(X, axis=1, keepdims=True)
    norms[norms == 0] = 1e-10
    X_normalized = X / norms

    # HDBSCAN labels a two-point duplicate set as noise because there is no
    # third point to establish density, even though it is a valid bounded
    # refinement cluster. Preserve the intended min_cluster_size=2 contract.
    if len(face_ids) == 2 and np.linalg.norm(X_normalized[0] - X_normalized[1]) <= 0.3:
        return [set(face_ids)]
    
    # Run HDBSCAN
    try:
        from sklearn.cluster import HDBSCAN
        clusterer = HDBSCAN(min_cluster_size=2, metric='euclidean')
        labels = clusterer.fit_predict(X_normalized)
    except ImportError:
        # Fallback to DBSCAN if older scikit-learn
        from sklearn.cluster import DBSCAN
        clusterer = DBSCAN(eps=0.3, min_samples=2, metric='euclidean')
        labels = clusterer.fit_predict(X_normalized)
        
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
