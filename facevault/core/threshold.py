DEFAULT_THRESHOLD = 0.32
HARD_CEILING = 0.42
DEFAULT_THRESHOLD_FLOOR = 0.20
MIN_N_FOR_DYNAMIC = 5

def compute_accept_threshold(member_count: int, intra_mean: float, intra_std: float, k: float = 1.5) -> float:
    if member_count < MIN_N_FOR_DYNAMIC:
        return DEFAULT_THRESHOLD
    
    dynamic = intra_mean - k * intra_std
    return min(HARD_CEILING, max(DEFAULT_THRESHOLD_FLOOR, dynamic))
