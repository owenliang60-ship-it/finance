"""Exclusions from live stock selection, independent of legacy Core sector rules.

Keep historical membership, security identities and explicit portfolio overlays.
"""
LIVE_POOL_EXCLUSIONS = frozenset({"AMCR", "CRH", "DRI", "JBS", "MSTR"})


def excluded_from_pool(symbol: str) -> bool:
    return (symbol or "").strip().upper() in LIVE_POOL_EXCLUSIONS
