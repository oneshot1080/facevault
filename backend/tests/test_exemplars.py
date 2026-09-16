import pytest
import numpy as np
from facevault.core.exemplars import update_exemplars

def test_exemplars_under_max_limit():
    exemplars = [np.array([1.0, 0.0]), np.array([0.0, 1.0])]
    new_vec = np.array([0.7, 0.7])
    
    updated = update_exemplars(exemplars, new_vec, max_exemplars=8)
    assert len(updated) == 3
    assert np.allclose(updated[-1], new_vec)

def test_exemplar_replacement_by_diversity():
    # If limit (e.g. 3) is reached, replace the least diverse exemplar
    ex1 = np.array([1.0, 0.0])
    ex2 = np.array([0.99, 0.01]) # Very redundant to ex1
    ex3 = np.array([0.0, 1.0])   # Outlier
    exemplars = [ex1, ex2, ex3]
    
    # New candidate vector
    new_vec = np.array([0.7, 0.7])
    
    updated = update_exemplars(exemplars, new_vec, max_exemplars=3)
    # The redundant ex2 (or ex1) should be replaced because replacing it maintains or increases diversity
    assert len(updated) == 3
    # Check that ex3 remains (it is the distinct outlier)
    assert any(np.allclose(x, ex3) for x in updated)


def test_update_exemplar_pairs_preserves_ids():
    from facevault.core.exemplars import update_exemplar_pairs

    # All initial exemplars are tightly clustered around [1, 0]
    pairs = [
        (101, np.array([1.0, 0.0])),
        (102, np.array([0.99, 0.01])),
        (103, np.array([0.98, 0.02])),
    ]
    # New vector is an orthogonal outlier [0, 1] which vastly increases diversity
    new_pair = (200, np.array([0.0, 1.0]))

    updated = update_exemplar_pairs(pairs, new_pair[0], new_pair[1], max_exemplars=3)
    assert len(updated) == 3
    retained_ids = [p[0] for p in updated]
    # New face 200 must be included because it vastly expands the subspace
    assert 200 in retained_ids
    # Exactly one redundant face was replaced
    assert len(set(retained_ids) & {101, 102, 103}) == 2


def test_default_max_exemplars_is_16():
    from facevault.core.exemplars import update_exemplar_pairs

    pairs = [(i, np.random.randn(512).astype(np.float32)) for i in range(1, 16)]
    # 15 existing pairs
    assert len(pairs) == 15
    new_pair = (16, np.random.randn(512).astype(np.float32))
    updated = update_exemplar_pairs(pairs, new_pair[0], new_pair[1])
    assert len(updated) == 16  # Can hold 16 exemplars now


def test_update_exemplar_pairs_preserves_anchor_slot_zero():
    from facevault.core.exemplars import update_exemplar_pairs

    # Slot 0 is the canonical frontal centroid anchor
    anchor_id = 1
    anchor_vec = np.array([1.0, 0.0], dtype=np.float32)

    # Slots 1 and 2 are peripheral vectors
    pairs = [
        (anchor_id, anchor_vec),
        (2, np.array([0.707, 0.707], dtype=np.float32)),
        (3, np.array([0.0, 1.0], dtype=np.float32)),
    ]

    # Extreme peripheral candidate arrives
    new_candidate = (4, np.array([-0.707, 0.707], dtype=np.float32))

    updated = update_exemplar_pairs(pairs, new_candidate[0], new_candidate[1], max_exemplars=3)
    retained_ids = [p[0] for p in updated]

    # Anchor slot 0 MUST NEVER be evicted
    assert anchor_id in retained_ids
    assert updated[0][0] == anchor_id


def test_update_exemplar_replaces_most_redundant_pair():
    from facevault.core.exemplars import update_exemplar_pairs

    # Slot 0 is anchor [1, 0]
    # Slot 1 is [0, 1]
    # Slot 2 is [0.01, 0.99] (almost identical to Slot 1, cosine similarity > 0.999)
    pairs = [
        (10, np.array([1.0, 0.0], dtype=np.float32)),
        (20, np.array([0.0, 1.0], dtype=np.float32)),
        (21, np.array([0.01, 0.99], dtype=np.float32)),
    ]

    # New distinct angle
    new_pair = (30, np.array([0.707, -0.707], dtype=np.float32))
    updated = update_exemplar_pairs(pairs, new_pair[0], new_pair[1], max_exemplars=3)
    retained_ids = [p[0] for p in updated]

    # The redundant candidate (21) should be evicted; 10 (anchor), 20 and 30 are kept
    assert 10 in retained_ids
    assert 20 in retained_ids
    assert 30 in retained_ids
    assert 21 not in retained_ids


