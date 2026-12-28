"""Rank companies by composite score (higher = better financial health in this framework)."""

from __future__ import annotations

import pandas as pd


def rank_companies(scores: pd.DataFrame, score_column: str = "composite_score") -> pd.DataFrame:
    """Share ranks for ties (1, 1, 3) and leave missing scores unranked."""
    out = scores.copy()
    if score_column not in out.columns:
        raise KeyError(f"Missing score column {score_column}")
    out = out.sort_values(score_column, ascending=False, kind="stable", na_position="last")
    out["health_rank"] = out[score_column].rank(method="min", ascending=False).astype("Int64")
    return out
