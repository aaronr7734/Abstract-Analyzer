"""Excel I/O operations for abstract data."""

import warnings
from pathlib import Path
from typing import Any, Callable, TypeVar

import pandas as pd

from .models import AbstractInput, ProcessingResult
from .utils import parse_datetime_safe, sanitize_for_excel

T = TypeVar("T")


def _safe_get(row: Any, field: str, convert: Callable[[Any], T], default: T | None = None) -> T | None:
    """Safely get and convert a field value from a row."""
    value = row.get(field)
    if pd.notna(value):
        try:
            return convert(value)
        except (ValueError, TypeError):
            return default
    return default


def _parse_cost(value: Any) -> float | None:
    """Parse cost value, handling $X.XXXX format."""
    if pd.isna(value):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    # Handle "$X.XXXX" format
    s = str(value).strip()
    if s.startswith("$"):
        s = s[1:]
    try:
        return float(s)
    except ValueError:
        return None


def _format_cost(cost: float | None) -> str | None:
    """Format cost as $X.XXXX string."""
    if cost is None:
        return None
    return f"${cost:.4f}"


def load_abstracts(file_path: Path, limit: int | None = None) -> list[AbstractInput]:
    """Load abstracts from Excel file with optional limit."""
    try:
        df = pd.read_excel(file_path, engine="openpyxl")
    except FileNotFoundError:
        raise FileNotFoundError(f"Input file not found: {file_path}")
    except Exception as e:
        raise ValueError(f"Failed to read Excel file '{file_path}': {e}")

    # Expected columns (case-insensitive matching)
    col_map = {}
    for col in df.columns:
        col_lower = col.lower().strip()
        if col_lower == "row":
            col_map["row"] = col
        elif col_lower == "year":
            col_map["year"] = col
        elif "session" in col_lower and "title" in col_lower:
            col_map["session_title"] = col
        elif "individual" in col_lower and "title" in col_lower and "abstract" not in col_lower:
            col_map["talk_title"] = col
        elif "abstract" in col_lower:
            col_map["abstract_text"] = col

    # Check required columns
    required = ["row", "year", "session_title", "talk_title", "abstract_text"]
    missing = [r for r in required if r not in col_map]
    if missing:
        raise ValueError(f"Missing required columns: {missing}")

    # Apply limit
    if limit:
        df = df.head(limit)

    # Convert to list of AbstractInput
    abstracts = []
    skipped = 0
    skipped_empty = 0
    for _, row in df.iterrows():
        try:
            # Check for empty/NaN abstract text (pandas reads empty as NaN -> 'nan')
            raw_abstract = row[col_map["abstract_text"]]
            if pd.isna(raw_abstract):
                skipped_empty += 1
                continue
            abstract_text = str(raw_abstract).strip()
            if not abstract_text or abstract_text.lower() == "nan":
                skipped_empty += 1
                continue

            abstract = AbstractInput(
                row=int(row[col_map["row"]]),
                year=int(row[col_map["year"]]),
                session_title=str(row[col_map["session_title"]] or ""),
                talk_title=str(row[col_map["talk_title"]] or ""),
                abstract_text=abstract_text,
            )
            abstracts.append(abstract)
        except (ValueError, TypeError):
            skipped += 1
            continue

    if skipped > 0:
        warnings.warn(f"Skipped {skipped} malformed rows in {file_path.name}")
    if skipped_empty > 0:
        warnings.warn(f"Skipped {skipped_empty} rows with empty abstract text in {file_path.name}")

    return abstracts


def load_existing_results(file_path: Path) -> list[ProcessingResult]:
    """Load existing results from output file for resume functionality.

    Note: Only completed results are saved to the output file, so all loaded
    results are marked as completed. Failed tasks are retried on resume.
    """
    if not file_path.exists():
        return []

    try:
        df = pd.read_excel(file_path, engine="openpyxl")
    except Exception as e:
        raise ValueError(f"Failed to read existing results from '{file_path}': {e}")

    results = []
    for _, row in df.iterrows():
        try:
            result = ProcessingResult(
                row=int(row["row"]),
                year=int(row["year"]),
                session_title=str(row.get("session_title", "")),
                talk_title=str(row.get("talk_title", "")),
                abstract_text=str(row.get("abstract_text", "")),
                model=str(row["model"]),
                run=int(row["run"]),
                status="completed",  # All rows in output file are completed
                timestamp=parse_datetime_safe(row.get("timestamp")),
                error_message=None,
                political_valence5_score=_safe_get(row, "political_valence5_score", int),
                political_valence5_rationale=_safe_get(row, "political_valence5_rationale", str),
                activism_bin=_safe_get(row, "activism_bin", int),
                activism_rationale=_safe_get(row, "activism_rationale", str),
                normative_framing_score=_safe_get(row, "normative_framing_score", int),
                normative_rationale=_safe_get(row, "normative_rationale", str),
                key_topic=_safe_get(row, "key_topic", str),
                key_topic_rationale=_safe_get(row, "key_topic_rationale", str),
                keywords=_safe_get(row, "keywords", str),
                prompt_tokens=None,  # Token counts no longer in output
                completion_tokens=None,
                cached_tokens=None,
                cost=_parse_cost(row.get("cost")),
            )
            results.append(result)
        except (ValueError, TypeError, KeyError):
            # Skip malformed rows
            continue

    return results


def save_results(results: list[ProcessingResult], file_path: Path) -> None:
    """Save processing results to Excel file.

    Only completed results are saved. Output includes input columns,
    model evaluations, and cost. Metadata like timestamps and token
    counts are tracked in job files, not output.
    """
    # Filter to only completed results
    completed_results = [r for r in results if r.status == "completed"]
    if not completed_results:
        return

    # Convert to list of dicts with simplified columns
    # Sanitize all string fields to remove illegal Excel/XML control characters
    data = []
    for result in completed_results:
        data.append({
            # Input columns
            "row": result.row,
            "year": result.year,
            "session_title": sanitize_for_excel(result.session_title),
            "talk_title": sanitize_for_excel(result.talk_title),
            "abstract_text": sanitize_for_excel(result.abstract_text),
            # Identifiers
            "model": result.model,
            "run": result.run,
            # Model evaluations (LLM-generated text needs sanitization)
            "political_valence5_score": result.political_valence5_score,
            "political_valence5_rationale": sanitize_for_excel(result.political_valence5_rationale),
            "activism_bin": result.activism_bin,
            "activism_rationale": sanitize_for_excel(result.activism_rationale),
            "normative_framing_score": result.normative_framing_score,
            "normative_rationale": sanitize_for_excel(result.normative_rationale),
            "key_topic": sanitize_for_excel(result.key_topic),
            "key_topic_rationale": sanitize_for_excel(result.key_topic_rationale),
            "keywords": sanitize_for_excel(result.keywords),
            # Cost (formatted as currency)
            "cost": _format_cost(result.cost),
        })

    df = pd.DataFrame(data)

    # Ensure parent directory exists
    file_path.parent.mkdir(parents=True, exist_ok=True)

    # Save to Excel
    try:
        df.to_excel(file_path, index=False, engine="openpyxl")
    except PermissionError:
        raise PermissionError(f"Cannot write to '{file_path}' - file may be open")
    except Exception as e:
        raise ValueError(f"Failed to save results to '{file_path}': {e}")
