import numpy as np
import pandas as pd
import pytest

from ranking.ranker import rank_companies
from scoring.composite import compute_composite_scores
from src.config import load_config, project_root


def test_composite_ranking_order():
    """Three synthetic peers: highest ROE should not always win every pillar but composite orders."""
    latest = pd.DataFrame(
        {
            "fiscal_year": [2023, 2023, 2023],
            "roe": [0.20, 0.10, 0.15],
            "roa": [0.10, 0.05, 0.08],
            "net_profit_margin": [0.10, 0.05, 0.08],
            "current_ratio": [1.5, 1.2, 1.0],
            "quick_ratio": [1.0, 0.8, 0.6],
            "debt_to_equity": [0.5, 1.0, 2.0],
            "interest_coverage": [10.0, 5.0, 2.0],
            "asset_turnover": [2.0, 1.5, 1.0],
            "inventory_turnover": [8.0, 6.0, 4.0],
            "piotroski_f_score": [5.0, 5.0, 5.0],
        },
        index=["A", "B", "C"],
    )
    cfg = {
        "composite_weights": {
            "profitability": 1.0,
            "liquidity": 0.0,
            "leverage": 0.0,
            "efficiency": 0.0,
        },
        "pillar_metrics": {
            "profitability": {"roe": 1.0, "roa": 0.0, "net_profit_margin": 0.0},
            "liquidity": {"current_ratio": 0.5, "quick_ratio": 0.5},
            "leverage": {"debt_to_equity": 0.5, "interest_coverage": 0.5},
            "efficiency": {"asset_turnover": 0.5, "inventory_turnover": 0.5},
        },
        "piotroski_blend": 0.0,
    }
    out = compute_composite_scores(latest, cfg)
    # Profitability pillar uses ROE only → ordering follows ROE: A (20%) > C (15%) > B (10%)
    assert out.loc["A", "composite_score"] > out.loc["C", "composite_score"]
    assert out.loc["C", "composite_score"] > out.loc["B", "composite_score"]


@pytest.mark.parametrize(
    ("metric", "values"),
    [
        ("roe", [-2, -1, -1, None, np.inf]),
        ("interest_coverage", [-5, -2, -2, None, -np.inf]),
        ("debt_to_equity", [4, 1, 1, None, -np.inf]),
    ],
)
def test_only_observed_peers_earn_percentiles(metric, values):
    cfg = load_config()["scoring"]
    latest = pd.DataFrame(index=list("ABCDE"))
    for pillar, metrics in cfg["pillar_metrics"].items():
        cfg["composite_weights"][pillar] = float(metric in metrics)
        for name in metrics:
            latest[name] = values if name == metric else np.nan
            if metric in metrics:
                metrics[name] = float(name == metric)
    cfg["piotroski_blend"] = 0.0
    result = compute_composite_scores(latest, cfg)
    assert result["composite_score"].tolist() == pytest.approx([100 / 3, 250 / 3, 250 / 3, 0, 0])
    assert result["score_coverage_pct"].tolist() == [100, 100, 100, 0, 0]


def test_equal_scores_share_competition_rank_and_missing_scores_stay_unranked():
    rows = pd.DataFrame({"composite_score": [80, np.nan, 90, 90]}, index=list("ABCD"))
    ranked = rank_companies(rows)
    assert ranked.index.tolist() == ["C", "D", "A", "B"]
    assert ranked["health_rank"].iloc[:3].tolist() == [1, 1, 3]
    assert pd.isna(ranked.loc["B", "health_rank"])


def test_csv_scores_and_loss_of_any_one_observation():
    cfg = load_config()["scoring"]
    latest = pd.read_csv(project_root() / "output/rankings_latest.csv", index_col="ticker")
    baseline = compute_composite_scores(latest, cfg)
    assert baseline["composite_score"].tolist() == pytest.approx(latest["composite_score"].tolist())
    assert (baseline["score_coverage_pct"] == 100).all()
    blend = cfg["piotroski_blend"]
    weights = {"piotroski_f_score": blend}
    for pillar, metrics in cfg["pillar_metrics"].items():
        for metric, weight in metrics.items():
            weights[metric] = (1 - blend) * cfg["composite_weights"][pillar] * weight
    for ticker in latest.index:
        for metric, weight in weights.items():
            incomplete = latest.copy()
            incomplete.loc[ticker, metric] = np.nan
            row = compute_composite_scores(incomplete, cfg).loc[ticker]
            assert row["composite_score"] <= baseline.loc[ticker, "composite_score"], (ticker, metric)
            assert row["score_coverage_pct"] == pytest.approx(100 * (1 - weight))


def test_missing_f_score_does_not_replace_a_low_score_with_high_pillars():
    cfg = load_config()["scoring"]
    latest = pd.read_csv(project_root() / "output/rankings_latest.csv", index_col="ticker")
    latest["piotroski_f_score"] = 0
    zero = compute_composite_scores(latest, cfg)
    absent = compute_composite_scores(latest.drop(columns="piotroski_f_score"), cfg)
    pd.testing.assert_series_equal(absent["composite_score"], zero["composite_score"])
    assert absent["piotroski_score_0_100"].isna().all()
    assert (absent["score_coverage_pct"] == 75).all()


def test_debt_free_company_leads_interest_coverage():
    from features.ratios import compute_ratio_panel

    def company(ticker, debt, interest):
        return {"ticker": ticker, "fiscal_year": 2023, "total_debt": debt, "interest_expense": interest,
                "operating_income": 30.0, "shareholders_equity": 100.0, "total_assets": 200.0}

    panel = pd.DataFrame([
        company("NONE", 0.0, np.nan), company("ZERO", 0.0, 0.0), company("SOME", 50.0, 3.0),
        company("MORE", 90.0, 10.0), company("LOST", 90.0, np.nan),
    ]).set_index(["ticker", "fiscal_year"])
    ratios = compute_ratio_panel(panel)
    assert ratios["interest_coverage"].droplevel(1).loc[["NONE", "ZERO", "LOST"]].isna().all()
    cfg = {"composite_weights": {"leverage": 1}, "piotroski_blend": 0,
           "pillar_metrics": {"leverage": {"interest_coverage": 1}}}
    scores = compute_composite_scores(ratios, cfg).droplevel(1)
    assert scores["score_leverage"].to_dict() == {"NONE": 87.5, "ZERO": 87.5, "SOME": 50.0, "MORE": 25.0, "LOST": 0.0}
    assert scores.loc["NONE", "score_coverage_pct"] == 100 and scores.loc["LOST", "score_coverage_pct"] == 0
