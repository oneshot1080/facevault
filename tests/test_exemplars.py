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
