import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from src import pipeline


def test_export_and_refresh(tmp_path):
    path = Path(__file__).resolve().parents[1] / "output" / "ratios_panel.csv"
    raw = pd.read_csv(path).set_index(["ticker", "fiscal_year"]).loc[:, "total_current_assets":]
    raw.attrs["fetched_at_utc"] = "2026-01-01T00:00:00+00:00"
    raw.loc["WMT", "shareholders_equity"] = float("nan")
    with patch.object(pipeline, "project_root", return_value=tmp_path), patch.object(
        pipeline, "load_multi_company_panel", return_value=raw
    ) as loader:
        result = pipeline.run_pipeline(refresh=True)
    assert loader.call_args.kwargs["refresh"]
    assert loader.call_args.kwargs["max_age_hours"] == 24
    folder = Path(result["output_dir"])
    summary = json.loads((folder / "run_summary.json").read_text(), parse_constant=lambda v: int(v))
    assert summary["fetched_at_utc"] == raw.attrs["fetched_at_utc"]
    exported = pd.read_csv(folder / "rankings_latest.csv").set_index("ticker")
    assert len(exported) == len(summary["rankings"]) == 5
    assert exported.loc["WMT", "score_coverage_pct"] < 100
    for row in summary["rankings"]:
        assert row["health_rank"] == exported.loc[row["ticker"], "health_rank"]
