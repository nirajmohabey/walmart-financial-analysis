"""Offline tests for the statement panel cache using real temporary Parquet files."""

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pandas as pd
import pyarrow.parquet as pq
import pytest

from src import loader


@pytest.fixture(autouse=True)
def fetch(monkeypatch):
    def statements(ticker, min_year, max_year):
        return pd.DataFrame(
            {"ticker": [ticker], "fiscal_year": [2024], "revenue": [stub.call_count]}
        )

    stub = Mock(side_effect=statements)
    monkeypatch.setattr(loader, "load_ticker_statements", stub)
    return stub


def load(folder, **kwargs):
    return loader.load_multi_company_panel(["WMT"], folder, True, **kwargs)


def test_fresh_cache_preserves_original_timestamp_and_rows(tmp_path, fetch):
    first = load(tmp_path)
    again = load(tmp_path)
    pd.testing.assert_frame_equal(first, again)
    assert fetch.call_count == 1
    timestamp = first.attrs["fetched_at_utc"]
    assert datetime.fromisoformat(timestamp).utcoffset() == timedelta(0)
    assert again.attrs["fetched_at_utc"] == timestamp
    assert "fetched_at_utc" not in first.columns


def test_ttl_boundary_and_future_timestamps(tmp_path, fetch, monkeypatch):
    now = datetime(2025, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(loader, "_utc_now", lambda: now)
    load(tmp_path)
    now += timedelta(hours=23, minutes=59)
    load(tmp_path)
    assert fetch.call_count == 1
    now += timedelta(minutes=1)
    load(tmp_path)
    assert fetch.call_count == 2
    now += timedelta(minutes=30)
    load(tmp_path, max_age_hours=0.5)
    assert fetch.call_count == 3
    now -= timedelta(seconds=1)
    load(tmp_path)
    assert fetch.call_count == 4
    load(tmp_path, max_age_hours=0)
    assert fetch.call_count == 5


@pytest.mark.parametrize("ttl", [-1, float("nan"), float("inf"), None, True, "24"])
def test_invalid_ttl_cannot_disable_expiration(tmp_path, fetch, ttl):
    with pytest.raises(ValueError, match="max_age_hours"):
        load(tmp_path, max_age_hours=ttl)
    fetch.assert_not_called()


@pytest.mark.parametrize(
    "timestamp", [None, b"nonsense", b"2025-01-01T00:00:00", b"\xff"]
)
def test_legacy_or_invalid_metadata_is_replaced(tmp_path, fetch, timestamp):
    load(tmp_path)
    path = next(tmp_path.glob("*.parquet"))
    table = pq.read_table(path)
    metadata = {} if timestamp is None else {b"fetched_at_utc": timestamp}
    pq.write_table(table.replace_schema_metadata(metadata), path)
    assert load(tmp_path)["revenue"].item() == 2
    load(tmp_path)
    assert fetch.call_count == 2


def test_corrupt_file_and_wrong_ticker_are_refetched(tmp_path, fetch):
    load(tmp_path)
    path = next(tmp_path.glob("*.parquet"))
    path.write_bytes(b"partial download")
    assert load(tmp_path)["revenue"].item() == 2
    table = pq.read_table(path)
    pq.write_table(table.set_column(0, "ticker", [["OTHER"]]), path)
    assert load(tmp_path)["revenue"].item() == 3


def test_refresh_skips_read_and_replaces_cache(tmp_path, fetch, monkeypatch):
    load(tmp_path)
    with monkeypatch.context() as scoped:
        scoped.setattr(
            pq, "read_table", Mock(side_effect=AssertionError("unexpected read"))
        )
        assert load(tmp_path, refresh=True)["revenue"].item() == 2
    assert load(tmp_path)["revenue"].item() == 2
    assert fetch.call_count == 2


def test_disabled_cache_reads_and_writes_nothing(tmp_path, fetch):
    missing = tmp_path / "unused"
    direct = loader.load_multi_company_panel(["WMT"], missing, False)
    assert "fetched_at_utc" in direct.attrs
    assert not missing.exists()
    load(tmp_path)
    loader.load_multi_company_panel(["WMT"], tmp_path, False, refresh=True)
    assert load(tmp_path)["revenue"].item() == 2
    assert fetch.call_count == 3


def test_failed_refresh_keeps_previous_data(tmp_path, fetch):
    original = load(tmp_path)
    fetch.side_effect = RuntimeError("offline")
    with pytest.raises(RuntimeError, match="offline"):
        load(tmp_path, refresh=True)
    fetch.side_effect = None
    fetch.return_value = pd.DataFrame()
    with pytest.raises(ValueError, match="No financial statement data"):
        load(tmp_path, refresh=True)
    pd.testing.assert_frame_equal(load(tmp_path), original)


def test_failed_write_keeps_original_parquet(tmp_path, monkeypatch):
    original = load(tmp_path)
    monkeypatch.setattr(pq, "write_table", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        load(tmp_path, refresh=True)
    pd.testing.assert_frame_equal(load(tmp_path), original)
    assert len(list(tmp_path.iterdir())) == 1


def test_partial_refresh_cannot_replace_other_peers(tmp_path, fetch):
    original = loader.load_multi_company_panel([" wmt ", "tgt"], tmp_path, True)
    peers = ["TGT", "WMT"]
    cached = loader.load_multi_company_panel(peers, tmp_path, True)
    pd.testing.assert_frame_equal(original, cached)
    assert fetch.call_count == 2
    fetch.side_effect = [
        pd.DataFrame({"ticker": ["TGT"], "fiscal_year": [2024], "revenue": [999]}),
        RuntimeError("timeout"),
    ]
    with pytest.raises(RuntimeError, match="timeout"):
        loader.load_multi_company_panel(peers, tmp_path, True, refresh=True)
    cached = loader.load_multi_company_panel(peers, tmp_path, True)
    pd.testing.assert_frame_equal(original, cached)


def test_year_range_and_ticker_set_are_part_of_cache_key(tmp_path, fetch):
    load(tmp_path, min_year=2023, max_year=2024)
    load(tmp_path, min_year=2024, max_year=2024)
    loader.load_multi_company_panel(
        ["TGT"], tmp_path, True, min_year=2024, max_year=2024
    )
    assert load(tmp_path, min_year=2023, max_year=2024)["revenue"].item() == 1
    assert fetch.call_count == 3
    assert len(list(tmp_path.glob("*.parquet"))) == 3


def test_duplicate_fiscal_year_is_not_cached(tmp_path, fetch):
    original = load(tmp_path)
    fetch.side_effect = None
    fetch.return_value = pd.concat([original, original]).reset_index()
    with pytest.raises(ValueError, match="Duplicate"):
        load(tmp_path, refresh=True)
    pd.testing.assert_frame_equal(load(tmp_path), original)
