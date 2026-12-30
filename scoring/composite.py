"""Cross-sectional financial health scores with fixed weights for incomplete observations."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def _normalize_weights(d: dict[str, float]) -> dict[str, float]:
    weights = {key: float(value) for key, value in d.items()}
    total = sum(weights.values())
    if not np.isfinite(total) or total <= 0 or any(w < 0 for w in weights.values()):
        raise ValueError("Weights must be finite and nonnegative with a positive sum")
    return {key: weight / total for key, weight in weights.items()}


def _observations(df: pd.DataFrame, metric: str) -> pd.Series:
    if metric not in df:
        return pd.Series(np.nan, index=df.index)
    values = pd.to_numeric(df[metric], errors="coerce").astype(float)
    values = values.where(np.isfinite(values))
    if metric == "interest_coverage" and "no_debt" in df:
        # No interest to pay beats any finite coverage. Debt-free peers share the top rank.
        values = values.mask(df["no_debt"].fillna(False).astype(bool), np.inf)
    return values


def compute_composite_scores(
    latest: pd.DataFrame,
    scoring_cfg: dict[str, Any],
) -> pd.DataFrame:
    """Rank each ratio among finite peer observations, averaging tied ranks.

    Lower debt-to-equity earns more points. Other ratios favor higher values.
    A company without debt ranks at the top of interest coverage (``no_debt``).
    Missing inputs contribute zero points without redistributing their weights.
    ``score_coverage_pct`` reports the share of configured weight supported by
    observed inputs, including the Piotroski blend.
    """
    df = latest.copy()
    pillar_weights = _normalize_weights(scoring_cfg["composite_weights"])
    blend = float(scoring_cfg.get("piotroski_blend", 0.25))
    if not 0 <= blend <= 1:
        raise ValueError("piotroski_blend must be between 0 and 1")

    composite = pd.Series(0.0, index=df.index)
    coverage = pd.Series(0.0, index=df.index)
    for pillar, pillar_weight in pillar_weights.items():
        weights = _normalize_weights(scoring_cfg["pillar_metrics"][pillar])
        score = pd.Series(0.0, index=df.index)
        for metric, weight in weights.items():
            values = _observations(latest, metric)
            percentiles = values.rank(
                pct=True, method="average", ascending=metric != "debt_to_equity"
            )
            score += percentiles.fillna(0.0) * 100 * weight
            coverage += values.notna() * (pillar_weight * weight)
        df[f"score_{pillar}"] = score
        composite += score * pillar_weight
    df["composite_score_raw"] = composite

    f_score = _observations(latest, "piotroski_f_score")
    f_scaled = f_score.where(f_score.between(0, 9)) / 9.0 * 100
    df["piotroski_score_0_100"] = f_scaled
    df["composite_score"] = (1 - blend) * composite + blend * f_scaled.fillna(0.0)
    df["score_coverage_pct"] = (100 * ((1 - blend) * coverage + blend * f_scaled.notna())).round(10)

    return df
