"""Feature overrides — parse and validate ``feature_overrides.yaml``.

Loads a curated YAML file containing feature availability data that
cannot be detected via any AWS API.  Validates the schema, flags
entries whose ``last_verified`` date is older than 30 days as stale,
and returns structured :class:`FeatureOverrideEntry` objects.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

from src.models.parity import StaleEntry

logger = logging.getLogger(__name__)

_DEFAULT_OVERRIDES_PATH = Path(__file__).resolve().parent / "feature_overrides.yaml"
_STALE_THRESHOLD_DAYS = 30

_REQUIRED_FEATURE_FIELDS = {"service", "feature", "available_regions", "source_url", "last_verified"}


@dataclass
class FeatureOverrideEntry:
    """A single parsed entry from the feature overrides file."""

    service: str
    feature: str
    available_regions: list[str]
    source_url: str
    last_verified: str
    is_stale: bool


def _is_stale(last_verified_str: str, today: date | None = None) -> bool:
    """Return ``True`` when *last_verified_str* is more than 30 days before *today*."""
    today = today or date.today()
    try:
        last_verified_date = date.fromisoformat(str(last_verified_str))
    except (ValueError, TypeError):
        # If we can't parse the date, treat it as stale
        return True
    return (today - last_verified_date) > timedelta(days=_STALE_THRESHOLD_DAYS)


def load_feature_overrides(
    file_path: str | Path | None = None,
) -> list[FeatureOverrideEntry]:
    """Load and validate ``feature_overrides.yaml``.

    Returns an empty list when the file does not exist or is empty.

    Raises
    ------
    ValueError
        When the YAML content fails schema validation (missing metadata
        or malformed feature entries).
    """
    path = Path(file_path) if file_path is not None else _DEFAULT_OVERRIDES_PATH

    if not path.exists():
        logger.debug("Feature overrides file not found at %s", path)
        return []

    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return []

    if not isinstance(raw, dict):
        raise ValueError("feature_overrides.yaml must be a YAML mapping at the top level")

    # --- metadata validation ---
    metadata = raw.get("metadata")
    if metadata is None:
        raise ValueError("feature_overrides.yaml is missing required 'metadata' section")
    if not isinstance(metadata, dict):
        raise ValueError("'metadata' must be a mapping")
    for key in ("last_reviewed", "next_review"):
        if key not in metadata:
            raise ValueError(f"'metadata' section is missing required field '{key}'")

    # --- features validation ---
    features_raw = raw.get("features")
    if features_raw is None:
        return []
    if not isinstance(features_raw, list):
        raise ValueError("'features' must be a list")

    entries: list[FeatureOverrideEntry] = []
    for idx, item in enumerate(features_raw):
        if not isinstance(item, dict):
            raise ValueError(f"Feature entry at index {idx} must be a mapping")
        missing = _REQUIRED_FEATURE_FIELDS - set(item.keys())
        if missing:
            raise ValueError(
                f"Feature entry at index {idx} is missing required fields: {sorted(missing)}"
            )

        last_verified_str = str(item["last_verified"])
        entries.append(
            FeatureOverrideEntry(
                service=str(item["service"]),
                feature=str(item["feature"]),
                available_regions=list(item["available_regions"]),
                source_url=str(item["source_url"]),
                last_verified=last_verified_str,
                is_stale=_is_stale(last_verified_str),
            )
        )

    return entries


def get_stale_entries(entries: list[FeatureOverrideEntry]) -> list[StaleEntry]:
    """Return :class:`StaleEntry` objects for entries where ``is_stale`` is True."""
    return [
        StaleEntry(
            service=e.service,
            feature=e.feature,
            last_verified=e.last_verified,
            source_url=e.source_url,
        )
        for e in entries
        if e.is_stale
    ]
