"""AI Output Validation — validates enrichment text against source data.

Checks AI-generated text for statements that contradict deterministic
Parity Analyzer and Impact Assessor outputs.  Contradictions are
discarded and logged in a validation log.

Future improvement: This validation layer is pre-built for when the
enrichment module (``src/ai/enrichment.py``) switches from template-based
text to actual LLM-generated narratives. Currently the contradiction
checks rarely trigger since templates don't hallucinate, but they will
become essential once LLM calls are introduced.

Constraints (Requirements 18.1, 18.2):
  - Validate all AI-generated text against source deterministic data.
  - Discard contradicting statements; log each discrepancy.
"""

from __future__ import annotations

import datetime
import logging
import re

from pydantic import BaseModel, Field

from src.models.inventory import ResourceInventoryResult
from src.models.parity import ParityResult
from src.models.report import ValidationEntry

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# ValidationResult model
# ---------------------------------------------------------------------------

class ValidationResult(BaseModel):
    """Result of validating AI-generated text against source data."""

    validated_text: str
    entries: list[ValidationEntry] = Field(default_factory=list)
    is_valid: bool = True


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _log_entry(
    ai_statement: str,
    source_ref: str,
    contradiction_type: str,
) -> ValidationEntry:
    return ValidationEntry(
        timestamp=_now_iso(),
        ai_statement=ai_statement,
        source_data_reference=source_ref,
        contradiction_type=contradiction_type,
        action_taken="discarded",
    )


def _sentence_containing(text: str, keyword_pattern: re.Pattern[str]) -> str | None:
    """Return the first sentence that matches *keyword_pattern*."""
    for sentence in re.split(r"(?<=[.!?\n])\s*", text):
        if keyword_pattern.search(sentence):
            return sentence.strip()
    return None


# ---------------------------------------------------------------------------
# Contradiction checkers
# ---------------------------------------------------------------------------

def _check_service_available_contradictions(
    text: str,
    parity: ParityResult,
) -> list[tuple[str, ValidationEntry]]:
    """Detect claims that a gap service is 'available'."""
    hits: list[tuple[str, ValidationEntry]] = []
    gap_services = {g.service.lower() for g in parity.gaps.service_level}
    if not gap_services:
        return hits

    for gap_svc in gap_services:
        # Match patterns like "<service> is available" or "<service> are available"
        pattern = re.compile(
            rf"\b{re.escape(gap_svc)}\b[^.!?\n]{{0,60}}\bavailable\b",
            re.IGNORECASE,
        )
        sentence = _sentence_containing(text, pattern)
        if sentence:
            entry = _log_entry(
                ai_statement=sentence,
                source_ref=f"ParityResult.gaps.service_level contains '{gap_svc}'",
                contradiction_type="service_available_when_gap",
            )
            hits.append((sentence, entry))
            logger.warning(
                "Contradiction: text claims '%s' is available but it is a service-level gap",
                gap_svc,
            )
    return hits


def _check_resource_safe_contradictions(
    text: str,
    inventory: ResourceInventoryResult,
) -> list[tuple[str, ValidationEntry]]:
    """Detect claims that a blocked resource is 'safe'."""
    hits: list[tuple[str, ValidationEntry]] = []
    blocked_services = {
        r.resource.service.lower()
        for r in inventory.resources
        if r.status == "blocked"
    }
    if not blocked_services:
        return hits

    for svc in blocked_services:
        pattern = re.compile(
            rf"\b{re.escape(svc)}\b[^.!?\n]{{0,60}}\bsafe\b",
            re.IGNORECASE,
        )
        sentence = _sentence_containing(text, pattern)
        if sentence:
            entry = _log_entry(
                ai_statement=sentence,
                source_ref=f"ResourceInventoryResult has blocked resource for service '{svc}'",
                contradiction_type="resource_safe_when_blocked",
            )
            hits.append((sentence, entry))
            logger.warning(
                "Contradiction: text claims '%s' resource is safe but it is blocked",
                svc,
            )
    return hits


def _check_no_gaps_contradiction(
    text: str,
    parity: ParityResult,
) -> list[tuple[str, ValidationEntry]]:
    """Detect claims of 'no gaps' when gaps exist."""
    hits: list[tuple[str, ValidationEntry]] = []
    if parity.summary.total_gaps == 0:
        return hits

    pattern = re.compile(r"\bno\s+(parity\s+)?gaps?\b", re.IGNORECASE)
    sentence = _sentence_containing(text, pattern)
    if sentence:
        entry = _log_entry(
            ai_statement=sentence,
            source_ref=f"ParityResult.summary.total_gaps = {parity.summary.total_gaps}",
            contradiction_type="no_gaps_when_gaps_exist",
        )
        hits.append((sentence, entry))
        logger.warning(
            "Contradiction: text claims no gaps but %d gap(s) exist",
            parity.summary.total_gaps,
        )
    return hits


def _check_gap_count_contradictions(
    text: str,
    parity: ParityResult,
) -> list[tuple[str, ValidationEntry]]:
    """Detect claims about specific gap counts that don't match actual counts."""
    hits: list[tuple[str, ValidationEntry]] = []
    actual_total = parity.summary.total_gaps

    # Match patterns like "found 3 gaps" or "detected 10 gap(s)" or "5 parity gaps"
    pattern = re.compile(
        r"(\d+)\s+(?:parity\s+)?gap(?:s|\(s\))?(?:\s+(?:were\s+)?(?:found|detected|identified))?",
        re.IGNORECASE,
    )
    for match in pattern.finditer(text):
        claimed = int(match.group(1))
        if claimed != actual_total:
            # Find the enclosing sentence
            start = text.rfind("\n", 0, match.start())
            end = text.find("\n", match.end())
            sentence = text[start + 1 if start != -1 else 0 : end if end != -1 else len(text)].strip()
            # Also try sentence-level split
            for s in re.split(r"(?<=[.!?\n])\s*", text):
                if match.group(0) in s:
                    sentence = s.strip()
                    break

            entry = _log_entry(
                ai_statement=sentence,
                source_ref=f"ParityResult.summary.total_gaps = {actual_total}",
                contradiction_type="incorrect_gap_count",
            )
            hits.append((sentence, entry))
            logger.warning(
                "Contradiction: text claims %d gaps but actual count is %d",
                claimed,
                actual_total,
            )
    return hits


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def validate_enrichment(
    enrichment_text: str,
    parity_result: ParityResult,
    inventory_result: ResourceInventoryResult | None = None,
) -> ValidationResult:
    """Validate AI-generated enrichment text against source deterministic data.

    Returns a ``ValidationResult`` with contradictions removed and a log
    of every discrepancy found.

    Validates: Requirements 18.1, 18.2
    """
    all_hits: list[tuple[str, ValidationEntry]] = []

    # 1. Service "available" when it's a gap
    all_hits.extend(_check_service_available_contradictions(enrichment_text, parity_result))

    # 2. Resource "safe" when it's blocked
    if inventory_result is not None:
        all_hits.extend(_check_resource_safe_contradictions(enrichment_text, inventory_result))

    # 3. "No gaps" when gaps exist
    all_hits.extend(_check_no_gaps_contradiction(enrichment_text, parity_result))

    # 4. Incorrect gap counts
    all_hits.extend(_check_gap_count_contradictions(enrichment_text, parity_result))

    # Build cleaned text by removing contradicting sentences
    validated_text = enrichment_text
    for sentence, _ in all_hits:
        validated_text = validated_text.replace(sentence, "")

    # Collapse multiple blank lines left by removals
    validated_text = re.sub(r"\n{3,}", "\n\n", validated_text).strip()

    entries = [entry for _, entry in all_hits]

    if entries:
        logger.info(
            "AI validation found %d contradiction(s); statements discarded",
            len(entries),
        )

    return ValidationResult(
        validated_text=validated_text,
        entries=entries,
        is_valid=len(entries) == 0,
    )
