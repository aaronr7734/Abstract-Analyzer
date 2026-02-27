"""Batch processing logic for abstract analysis."""

import asyncio
from datetime import datetime, timezone
from typing import Callable

import ftfy

from .client import OpenRouterClient, analyze_single
from .models import (
    AbstractInput,
    ProcessingResult,
    ProcessingStats,
    ProcessingTask,
)


def normalize_text(text: str) -> str:
    """Fix encoding issues (curly quotes, em-dashes, mojibake) using ftfy."""
    if not text:
        return text
    return ftfy.fix_text(text)


def generate_tasks(
    abstracts: list[AbstractInput],
    models: list[str],
    runs_per_model: int,
) -> list[ProcessingTask]:
    """Generate all (abstract, model, run) task combinations."""
    tasks = []
    for abstract in abstracts:
        for model in models:
            for run in range(1, runs_per_model + 1):
                tasks.append(ProcessingTask(abstract=abstract, model=model, run=run))
    return tasks


def filter_tasks_for_resume(
    tasks: list[ProcessingTask],
    existing_results: list[ProcessingResult],
) -> list[ProcessingTask]:
    """Filter out completed tasks for resume. Failed tasks are retried."""
    # Build set of completed task keys
    completed = {
        (result.row, result.model, result.run)
        for result in existing_results
        if result.status == "completed"
    }

    # Filter out completed tasks (failed tasks are retried)
    return [task for task in tasks if task.key() not in completed]


def find_incomplete_results(
    results: list[ProcessingResult],
    required_fields: list[str] | None = None,
) -> list[ProcessingResult]:
    """Find results with missing required fields.

    Args:
        results: List of existing results
        required_fields: Fields to check. Defaults to ['keywords', 'key_topic_rationale', 'cost']

    Returns:
        List of results that have None/empty values in required fields
    """
    if required_fields is None:
        required_fields = ["keywords", "key_topic_rationale", "cost"]

    incomplete = []
    for result in results:
        for field in required_fields:
            value = getattr(result, field, None)
            if value is None or (isinstance(value, str) and not value.strip()):
                incomplete.append(result)
                break  # Only add once per result
    return incomplete


def tasks_from_results(
    results: list[ProcessingResult],
    abstracts: list[AbstractInput],
) -> list[ProcessingTask]:
    """Create ProcessingTasks from results, using abstracts for full text.

    Used by repair command to rebuild tasks for incomplete results.
    """
    # Build lookup: row -> AbstractInput
    abstract_by_row = {a.row: a for a in abstracts}

    tasks = []
    for result in results:
        abstract = abstract_by_row.get(result.row)
        if abstract:
            tasks.append(ProcessingTask(
                abstract=abstract,
                model=result.model,
                run=result.run,
            ))
    return tasks


def find_missing_results(
    abstracts: list[AbstractInput],
    existing_results: list[ProcessingResult],
    models: list[str],
    runs_per_model: int,
) -> list[ProcessingTask]:
    """Find tasks that should exist but are missing from results.

    Compares expected (row, model, run) combinations against actual results
    and returns tasks for the gaps.
    """
    # Build set of existing result keys
    existing_keys = {(r.row, r.model, r.run) for r in existing_results}

    # Find missing combinations
    missing_tasks = []
    for abstract in abstracts:
        for model in models:
            for run in range(1, runs_per_model + 1):
                key = (abstract.row, model, run)
                if key not in existing_keys:
                    missing_tasks.append(ProcessingTask(
                        abstract=abstract,
                        model=model,
                        run=run,
                    ))
    return missing_tasks


def _base_result_fields(task: ProcessingTask, timestamp: datetime) -> dict:
    """Extract common fields for ProcessingResult construction."""
    return {
        "row": task.abstract.row,
        "year": task.abstract.year,
        "session_title": task.abstract.session_title,
        "talk_title": task.abstract.talk_title,
        "abstract_text": task.abstract.abstract_text,
        "model": task.model,
        "run": task.run,
        "timestamp": timestamp,
    }


async def process_task(
    client: OpenRouterClient,
    task: ProcessingTask,
    semaphore: asyncio.Semaphore,
    on_start: Callable[[ProcessingTask], None] | None = None,
    on_complete: Callable[[ProcessingTask, ProcessingResult], None] | None = None,
) -> ProcessingResult:
    """Process a single task and return the result."""
    if on_start:
        on_start(task)

    # Normalize abstract text
    abstract_text = normalize_text(task.abstract.abstract_text)

    rating, usage, error = await analyze_single(
        client=client,
        abstract_text=abstract_text,
        model=task.model,
        semaphore=semaphore,
    )

    timestamp = datetime.now(timezone.utc)
    base_fields = _base_result_fields(task, timestamp)

    if rating and usage:
        result = ProcessingResult(
            **base_fields,
            status="completed",
            political_valence5_score=rating.political_valence5_score,
            political_valence5_rationale=rating.political_valence5_rationale,
            activism_bin=rating.activism_bin,
            activism_rationale=rating.activism_rationale,
            normative_framing_score=rating.normative_framing_score,
            normative_rationale=rating.normative_rationale,
            key_topic=rating.key_topic,
            key_topic_rationale=rating.key_topic_rationale,
            keywords=", ".join(rating.keywords),
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cached_tokens=usage.cached_tokens,
            cost=usage.cost,
        )
    else:
        result = ProcessingResult(
            **base_fields,
            status="failed",
            error_message=error,
        )

    if on_complete:
        on_complete(task, result)

    return result


async def process_batch(
    client: OpenRouterClient,
    tasks: list[ProcessingTask],
    concurrency: int,
    on_start: Callable[[ProcessingTask], None] | None = None,
    on_complete: Callable[[ProcessingTask, ProcessingResult], None] | None = None,
    on_stats_update: Callable[[ProcessingStats], None] | None = None,
) -> list[ProcessingResult]:
    """Process a batch of tasks concurrently with optional progress callbacks."""
    semaphore = asyncio.Semaphore(concurrency)
    stats = ProcessingStats(total=len(tasks))

    if on_stats_update:
        on_stats_update(stats)

    async def process_with_stats(task: ProcessingTask) -> ProcessingResult:
        result = await process_task(client, task, semaphore, on_start, on_complete)

        if result.status == "completed":
            stats.completed += 1
            stats.total_prompt_tokens += result.prompt_tokens or 0
            stats.total_completion_tokens += result.completion_tokens or 0
            stats.total_cached_tokens += result.cached_tokens or 0
            stats.total_cost += result.cost or 0.0
        else:
            stats.failed += 1

        if on_stats_update:
            on_stats_update(stats)

        return result

    # Process all tasks concurrently, capturing exceptions
    raw_results = await asyncio.gather(
        *[process_with_stats(task) for task in tasks],
        return_exceptions=True,
    )

    # Filter out exceptions, convert to failed results
    results: list[ProcessingResult] = []
    for i, r in enumerate(raw_results):
        if isinstance(r, BaseException):
            # Create failed result for unexpected exception
            task = tasks[i]
            failed_result = ProcessingResult(
                **_base_result_fields(task, datetime.now(timezone.utc)),
                status="failed",
                error_message=f"Unexpected error: {r}",
            )
            results.append(failed_result)
            stats.failed += 1
            if on_stats_update:
                on_stats_update(stats)
        else:
            results.append(r)

    return results
