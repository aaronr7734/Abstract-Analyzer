"""Shared utility functions."""

import re
from datetime import datetime, timezone

# Regex pattern for illegal Excel/XML control characters
# Allowed: tab (0x09), newline (0x0A), carriage return (0x0D)
# Illegal: 0x00-0x08, 0x0B, 0x0C, 0x0E-0x1F
_ILLEGAL_EXCEL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def sanitize_for_excel(value: str | None) -> str | None:
    """Remove illegal XML/Excel control characters from a string.

    Excel (via openpyxl) doesn't allow certain control characters in cells.
    This removes characters that would cause "cannot be used in worksheets" errors.

    Args:
        value: String to sanitize, or None.

    Returns:
        Sanitized string with illegal characters removed, or None if input was None.
    """
    if value is None:
        return None
    return _ILLEGAL_EXCEL_CHARS_RE.sub("", value)


def parse_datetime_safe(value: str | datetime | None) -> datetime:
    """Parse datetime with fallback to current time.

    Args:
        value: ISO datetime string, datetime object, or None.

    Returns:
        Parsed datetime, or current UTC time if parsing fails.
    """
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def extract_model_name(model_id: str) -> str:
    """Extract short model name from full identifier.

    Args:
        model_id: Full model identifier (e.g., 'openai/gpt-5-mini').

    Returns:
        Short model name (e.g., 'gpt-5-mini').
    """
    return model_id.split("/")[-1] if "/" in model_id else model_id
