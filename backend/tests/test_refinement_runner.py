import pytest
import numpy as np
from facevault.core.refinement_runner import run_hdbscan_refinement

def test_hdbscan_clustering():
    # Setup test vectors forming 2 distinct clusters
    # Cluster 1: near [1.0, 0.0]
    # Cluster 2: near [0.0, 1.0]
    embeddings = {
        1: np.array([1.0, 0.0, 0.0]),
        2: np.array([0.99, 0.01, 0.0]),
        3: np.array([0.0, 1.0, 0.0]),
        4: np.array([0.01, 0.99, 0.0])
    }
    
    proposed_clusters = run_hdbscan_refinement(embeddings)
    # Expected: 2 clusters returned
    # Format: list of list/set of face IDs
    assert len(proposed_clusters) >= 2


def test_hdbscan_groups_two_identical_embeddings():
    proposed_clusters = run_hdbscan_refinement({
        1: np.array([1.0, 0.0, 0.0]),
        2: np.array([1.0, 0.0, 0.0]),
    })

    assert {1, 2} in proposed_clusters
