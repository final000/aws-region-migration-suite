"""Tests for feature_overrides.yaml parsing and validation."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from textwrap import dedent

import pytest

from src.models.parity import StaleEntry
from src.tools.parity_analyzer.overrides import (
    FeatureOverrideEntry,
    _is_stale,
    get_stale_entries,
    load_feature_overrides,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_yaml(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "feature_overrides.yaml"
    p.write_text(dedent(content), encoding="utf-8")
    return p


VALID_YAML = """\
metadata:
  last_reviewed: "2026-03-25"
  next_review: "2026-04-25"

features:
  - service: Lambda
    feature: SnapStart
    available_regions: [us-east-1, eu-west-1]
    source_url: https://docs.aws.amazon.com/lambda/snapstart
    last_verified: "{fresh_date}"
  - service: RDS
    feature: Aurora Limitless
    available_regions: [us-east-1]
    source_url: https://docs.aws.amazon.com/rds/limitless
    last_verified: "2020-01-01"
"""


# ---------------------------------------------------------------------------
# _is_stale
# ---------------------------------------------------------------------------


class TestIsStale:
    def test_recent_date_not_stale(self) -> None:
        today = date(2026, 4, 1)
        assert _is_stale("2026-03-25", today) is False

    def test_old_date_is_stale(self) -> None:
        today = date(2026, 4, 1)
        assert _is_stale("2026-02-01", today) is True

    def test_exactly_30_days_not_stale(self) -> None:
        today = date(2026, 4, 1)
        boundary = (today - timedelta(days=30)).isoformat()
        assert _is_stale(boundary, today) is False

    def test_31_days_is_stale(self) -> None:
        today = date(2026, 4, 1)
        boundary = (today - timedelta(days=31)).isoformat()
        assert _is_stale(boundary, today) is True

    def test_unparseable_date_is_stale(self) -> None:
        assert _is_stale("not-a-date") is True


# ---------------------------------------------------------------------------
# load_feature_overrides — happy path
# ---------------------------------------------------------------------------


class TestLoadFeatureOverrides:
    def test_loads_valid_file(self, tmp_path: Path) -> None:
        fresh = date.today().isoformat()
        content = VALID_YAML.format(fresh_date=fresh)
        p = _write_yaml(tmp_path, content)

        entries = load_feature_overrides(p)
        assert len(entries) == 2
        assert entries[0].service == "Lambda"
        assert entries[0].feature == "SnapStart"
        assert entries[0].is_stale is False
        assert entries[1].service == "RDS"
        assert entries[1].is_stale is True

    def test_returns_empty_when_file_missing(self, tmp_path: Path) -> None:
        entries = load_feature_overrides(tmp_path / "nonexistent.yaml")
        assert entries == []

    def test_returns_empty_when_file_empty(self, tmp_path: Path) -> None:
        p = _write_yaml(tmp_path, "")
        entries = load_feature_overrides(p)
        assert entries == []

    def test_returns_empty_when_no_features_key(self, tmp_path: Path) -> None:
        content = """\
        metadata:
          last_reviewed: "2026-03-25"
          next_review: "2026-04-25"
        """
        p = _write_yaml(tmp_path, content)
        entries = load_feature_overrides(p)
        assert entries == []

    def test_available_regions_parsed(self, tmp_path: Path) -> None:
        fresh = date.today().isoformat()
        content = VALID_YAML.format(fresh_date=fresh)
        p = _write_yaml(tmp_path, content)
        entries = load_feature_overrides(p)
        assert entries[0].available_regions == ["us-east-1", "eu-west-1"]


# ---------------------------------------------------------------------------
# load_feature_overrides — validation errors
# ---------------------------------------------------------------------------


class TestLoadFeatureOverridesValidation:
    def test_missing_metadata_raises(self, tmp_path: Path) -> None:
        content = """\
        features:
          - service: Lambda
            feature: SnapStart
            available_regions: [us-east-1]
            source_url: https://example.com
            last_verified: "2026-03-25"
        """
        p = _write_yaml(tmp_path, content)
        with pytest.raises(ValueError, match="missing required 'metadata'"):
            load_feature_overrides(p)

    def test_metadata_missing_last_reviewed_raises(self, tmp_path: Path) -> None:
        content = """\
        metadata:
          next_review: "2026-04-25"
        features: []
        """
        p = _write_yaml(tmp_path, content)
        with pytest.raises(ValueError, match="last_reviewed"):
            load_feature_overrides(p)

    def test_metadata_missing_next_review_raises(self, tmp_path: Path) -> None:
        content = """\
        metadata:
          last_reviewed: "2026-03-25"
        features: []
        """
        p = _write_yaml(tmp_path, content)
        with pytest.raises(ValueError, match="next_review"):
            load_feature_overrides(p)

    def test_feature_entry_missing_field_raises(self, tmp_path: Path) -> None:
        content = """\
        metadata:
          last_reviewed: "2026-03-25"
          next_review: "2026-04-25"
        features:
          - service: Lambda
            feature: SnapStart
        """
        p = _write_yaml(tmp_path, content)
        with pytest.raises(ValueError, match="missing required fields"):
            load_feature_overrides(p)

    def test_non_mapping_top_level_raises(self, tmp_path: Path) -> None:
        p = _write_yaml(tmp_path, "- item1\n- item2\n")
        with pytest.raises(ValueError, match="YAML mapping"):
            load_feature_overrides(p)


# ---------------------------------------------------------------------------
# get_stale_entries
# ---------------------------------------------------------------------------


class TestGetStaleEntries:
    def test_returns_only_stale(self) -> None:
        entries = [
            FeatureOverrideEntry("A", "f1", [], "url1", "2020-01-01", True),
            FeatureOverrideEntry("B", "f2", [], "url2", date.today().isoformat(), False),
        ]
        stale = get_stale_entries(entries)
        assert len(stale) == 1
        assert isinstance(stale[0], StaleEntry)
        assert stale[0].service == "A"

    def test_returns_empty_when_none_stale(self) -> None:
        entries = [
            FeatureOverrideEntry("A", "f1", [], "url1", date.today().isoformat(), False),
        ]
        assert get_stale_entries(entries) == []

    def test_returns_empty_for_empty_input(self) -> None:
        assert get_stale_entries([]) == []
