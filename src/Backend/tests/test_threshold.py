import pytest
from facevault.core.threshold import compute_accept_threshold

def test_cold_start_threshold():
    # Fewer members than MIN_N_FOR_DYNAMIC (5) -> should return DEFAULT_THRESHOLD
    thresh = compute_accept_threshold(member_count=3, intra_mean=0.2, intra_std=0.05)
    assert thresh == 0.32

def test_dynamic_threshold():
    # Enough members -> compute_accept_threshold = intra_mean - k * intra_std
    # intra_mean = 0.35, intra_std = 0.05, k = 1.5 -> 0.35 - 0.075 = 0.275
    thresh = compute_accept_threshold(member_count=10, intra_mean=0.35, intra_std=0.05, k=1.5)
    assert pytest.approx(thresh) == 0.275

def test_threshold_boundaries():
    # Should be bounded by FLOOR (0.20) and HARD_CEILING (0.42)
    thresh_low = compute_accept_threshold(member_count=10, intra_mean=0.1, intra_std=0.01)
    assert thresh_low == 0.20
    
    thresh_high = compute_accept_threshold(member_count=10, intra_mean=0.6, intra_std=0.01)
    assert thresh_high == 0.42
