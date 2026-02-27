"""CLI entry point using Typer."""

import asyncio
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import (
    CHECKPOINT_INTERVAL,
    DEFAULT_CONCURRENCY,
    DEFAULT_INPUT_FILE,
    DEFAULT_MODELS,
    DEFAULT_OUTPUT_FILE,
    DEFAULT_RUNS_PER_MODEL,
    OPENROUTER_API_KEY,
    OPENROUTER_BASE_URL,
)
from .client import OpenRouterClient
from .display import ProgressDisplay
from .io import load_abstracts, load_existing_results, save_results
from .jobs import (
    JobConfig,
    delete_job,
    job_exists,
    list_jobs,
    load_job,
    save_job,
    update_job_timestamp,
)
from .models import ProcessingResult, ProcessingStats, ProcessingTask
from .processor import (
    filter_tasks_for_resume,
    find_incomplete_results,
    find_missing_results,
    generate_tasks,
    process_batch,
    tasks_from_results,
)

app = typer.Typer(
    name="abstract-analyzer",
    help="Analyze SPSP conference abstracts for political leaning using LLMs.",
    no_args_is_help=True,
)
console = Console()


def _compute_file_hash(file_path: Path) -> str:
    """Compute MD5 hash of file contents for modification detection."""
    hasher = hashlib.md5()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _result_key(result: ProcessingResult) -> tuple[int, str, int]:
    """Get unique key for a result (row, model, run)."""
    return (result.row, result.model, result.run)


def merge_results(
    existing: list[ProcessingResult],
    new: list[ProcessingResult],
    only_completed: bool = False,
) -> list[ProcessingResult]:
    """Merge results, with new results replacing existing ones with the same key.

    Args:
        existing: Existing results
        new: New results to merge in
        only_completed: If True, only replace if new result is completed (for repair)

    This ensures retried tasks replace their previous failed attempts.
    """
    # Build dict of existing results keyed by (row, model, run)
    merged = {_result_key(r): r for r in existing}
    # New results overwrite existing ones with same key
    for r in new:
        if only_completed and r.status != "completed":
            continue  # Don't replace with failed result
        merged[_result_key(r)] = r
    # Return in consistent order (by key)
    return [merged[k] for k in sorted(merged.keys())]


class ErrorLogger:
    """Logs errors to a file for later review."""

    def __init__(self, log_file: Path):
        self.log_file = log_file
        self.error_count = 0
        # Clear/create the log file with header
        with open(self.log_file, "w") as f:
            f.write(f"# Error log - {datetime.now(timezone.utc).isoformat()}\n")
            f.write("# Format: row | model | run | error_message\n")
            f.write("#" + "=" * 79 + "\n\n")

    def log_error(self, task: ProcessingTask, result: ProcessingResult) -> None:
        """Log a failed result to the error file."""
        if result.status != "failed":
            return
        self.error_count += 1
        with open(self.log_file, "a") as f:
            error_msg = result.error_message or "Unknown error"
            # Write in a readable format
            f.write(f"[{self.error_count}] Row {task.abstract.row} | {task.model} | Run {task.run}\n")
            f.write(f"    {error_msg}\n\n")


class ResultsCollector:
    """Collects results and saves incrementally to prevent data loss."""

    def __init__(
        self,
        output_file: Path,
        existing_results: list[ProcessingResult],
        checkpoint_interval: int = CHECKPOINT_INTERVAL,
        only_completed: bool = False,
    ):
        self.output_file = output_file
        self.existing_results = existing_results
        self.new_results: list[ProcessingResult] = []
        self.checkpoint_interval = checkpoint_interval
        self.only_completed = only_completed  # For repair: don't overwrite with failed
        self._since_last_save = 0

    def on_complete(self, task: ProcessingTask, result: ProcessingResult) -> None:
        """Called when a task completes. Saves periodically."""
        self.new_results.append(result)
        self._since_last_save += 1

        if self._since_last_save >= self.checkpoint_interval:
            self.save()

    def save(self) -> None:
        """Save all results to file. Only resets counter on success."""
        if not self.new_results:
            return
        all_results = merge_results(self.existing_results, self.new_results, only_completed=self.only_completed)
        try:
            save_results(all_results, self.output_file)
            self._since_last_save = 0  # Only reset on success
        except Exception as e:
            # Log warning but don't reset counter - will retry on next checkpoint
            console.print(f"[yellow]Warning:[/yellow] Checkpoint save failed: {e}")

    def get_results(self) -> list[ProcessingResult]:
        """Get all new results collected so far."""
        return self.new_results


@app.command()
def run(
    models: Annotated[
        str | None,
        typer.Option(
            "-m",
            "--models",
            help="Comma-separated list of model identifiers. Defaults to claude-haiku-4.5, gemini-3-flash-preview, gpt-5-mini.",
        ),
    ] = None,
    input_file: Annotated[
        Path,
        typer.Option(
            "-i",
            "--input",
            help="Path to input Excel file with abstracts.",
            exists=True,
            dir_okay=False,
        ),
    ] = Path(DEFAULT_INPUT_FILE),
    output_file: Annotated[
        Path,
        typer.Option(
            "-o",
            "--output",
            help="Path to output Excel file for results.",
            dir_okay=False,
        ),
    ] = Path(DEFAULT_OUTPUT_FILE),
    limit: Annotated[
        int | None,
        typer.Option(
            "-n",
            "--limit",
            help="Maximum abstracts to process per run (for batch processing). Omit to process all remaining.",
            min=1,
        ),
    ] = None,
    runs_per_model: Annotated[
        int,
        typer.Option(
            "-r",
            "--runs",
            help="Number of runs per model (for averaging).",
            min=1,
            max=10,
        ),
    ] = DEFAULT_RUNS_PER_MODEL,
    concurrency: Annotated[
        int,
        typer.Option(
            "-c",
            "--concurrency",
            help="Maximum concurrent API requests.",
            min=1,
            max=100,
        ),
    ] = DEFAULT_CONCURRENCY,
):
    """Start a new processing job.

    Example usage:

        abstract-analyzer run -i abstracts.xlsx -o results.xlsx

        abstract-analyzer run -m openai/gpt-5-mini -n 10
    """
    # Parse models or use defaults
    if models:
        model_list = [m.strip() for m in models.split(",") if m.strip()]
    else:
        model_list = DEFAULT_MODELS.copy()

    if not model_list:
        console.print("[red]Error:[/red] No valid models specified.")
        raise typer.Exit(1)

    # Check if job already exists
    input_file_str = str(input_file)
    if job_exists(input_file_str):
        console.print(f"[red]Error:[/red] A job already exists for '{input_file.name}'.")
        console.print("Use [bold]abstract-analyzer resume[/bold] to continue it,")
        console.print("or [bold]abstract-analyzer jobs --delete[/bold] to remove it.")
        raise typer.Exit(1)

    # Create job config with input file hash for modification detection
    now = datetime.now(timezone.utc)
    job = JobConfig(
        input_file=input_file_str,
        output_file=str(output_file),
        models=model_list,
        runs_per_model=runs_per_model,
        limit=limit,
        concurrency=concurrency,
        created_at=now,
        updated_at=now,
        input_file_hash=_compute_file_hash(input_file),
    )
    save_job(job)

    console.print("[bold]SPSP Abstract Analyzer[/bold]")
    console.print(f"  Models: {', '.join(model_list)}")
    console.print(f"  Input: {input_file}")
    console.print(f"  Output: {output_file}")
    console.print(f"  Runs per model: {runs_per_model}")
    console.print(f"  Concurrency: {concurrency}")
    if limit:
        console.print(f"  Limit: {limit} abstracts")
    console.print()

    # Run the async processing
    asyncio.run(_run_async(job))


@app.command()
def resume(
    input_file: Annotated[
        str,
        typer.Argument(help="Input filename to resume processing for."),
    ],
    limit: Annotated[
        int | None,
        typer.Option(
            "-n",
            "--limit",
            help="Maximum abstracts to process this session. Overrides saved job limit.",
            min=1,
        ),
    ] = None,
    concurrency: Annotated[
        int | None,
        typer.Option(
            "-c",
            "--concurrency",
            help="Maximum concurrent API requests. Overrides saved job concurrency.",
            min=1,
            max=100,
        ),
    ] = None,
):
    """Resume an existing job by input filename.

    Example usage:

        abstract-analyzer resume "SPSP Conference Abstracts--Final.xlsx"

        abstract-analyzer resume "SPSP Conference Abstracts--Final.xlsx" -n 100 -c 25
    """
    job = load_job(input_file)
    if not job:
        console.print(f"[red]Error:[/red] No active job for '{input_file}'.")
        console.print("Use [bold]abstract-analyzer run[/bold] to start a new job.")
        console.print("Use [bold]abstract-analyzer jobs[/bold] to see active jobs.")
        raise typer.Exit(1)

    # Apply session overrides (don't save back to job file)
    if limit is not None:
        job.limit = limit
    if concurrency is not None:
        job.concurrency = concurrency

    console.print("[bold]SPSP Abstract Analyzer[/bold] [dim](resuming)[/dim]")
    console.print(f"  Models: {', '.join(job.models)}")
    console.print(f"  Input: {job.input_file}")
    console.print(f"  Output: {job.output_file}")
    console.print(f"  Runs per model: {job.runs_per_model}")
    console.print(f"  Concurrency: {job.concurrency}")
    if job.limit:
        console.print(f"  Limit: {job.limit} abstracts")
    console.print()

    # Run the async processing
    asyncio.run(_run_async(job))


@app.command()
def repair(
    output_file: Annotated[
        Path,
        typer.Option(
            "-o",
            "--output",
            help="Path to results file to repair.",
            exists=True,
            dir_okay=False,
        ),
    ] = Path(DEFAULT_OUTPUT_FILE),
    input_file: Annotated[
        Path,
        typer.Option(
            "-i",
            "--input",
            help="Path to original input file (for abstract text).",
            exists=True,
            dir_okay=False,
        ),
    ] = Path(DEFAULT_INPUT_FILE),
    limit: Annotated[
        int | None,
        typer.Option(
            "-n",
            "--limit",
            help="Maximum number of results to repair this session.",
            min=1,
        ),
    ] = None,
    concurrency: Annotated[
        int,
        typer.Option(
            "-c",
            "--concurrency",
            help="Maximum concurrent API requests.",
            min=1,
            max=100,
        ),
    ] = DEFAULT_CONCURRENCY,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show what would be repaired without making changes."),
    ] = False,
    log_file: Annotated[
        Path | None,
        typer.Option(
            "--log",
            help="Path to write error log. Defaults to repair_errors.log",
            dir_okay=False,
        ),
    ] = None,
    checkpoint: Annotated[
        int,
        typer.Option(
            "--checkpoint",
            help="Save results every N completions. Lower = safer but slower.",
            min=1,
            max=500,
        ),
    ] = CHECKPOINT_INTERVAL,
):
    """Re-process rows with missing fields (keywords, key_topic_rationale, cost).

    Example usage:

        abstract-analyzer repair -o results.xlsx

        abstract-analyzer repair --dry-run  # Preview only
    """
    console.print("[bold]SPSP Abstract Analyzer[/bold] [dim](repair mode)[/dim]")
    console.print(f"  Results file: {output_file}")
    console.print(f"  Input file: {input_file}")
    console.print(f"  Concurrency: {concurrency}")
    console.print()

    # Load existing results
    console.print("Loading existing results...")
    existing_results = load_existing_results(output_file)
    console.print(f"  Found {len(existing_results)} total results")

    # Load abstracts from input file (needed for both incomplete and missing checks)
    console.print("Loading abstracts from input file...")
    abstracts = load_abstracts(input_file)
    console.print(f"  Loaded {len(abstracts)} abstracts")

    # Infer models and runs from existing results
    from collections import Counter
    models = sorted(set(r.model for r in existing_results))
    runs_per_model = max((r.run for r in existing_results), default=1)
    console.print(f"  Detected models: {', '.join(m.split('/')[-1] for m in models)}")
    console.print(f"  Detected runs per model: {runs_per_model}")

    # Find incomplete results (have row but missing fields)
    incomplete = find_incomplete_results(existing_results)

    # Find missing results (row/model/run combo doesn't exist at all)
    missing_tasks = find_missing_results(abstracts, existing_results, models, runs_per_model)

    # Build tasks from incomplete results
    incomplete_tasks = tasks_from_results(incomplete, abstracts)

    # Combine missing + incomplete (missing first - more critical, then dedup by key)
    seen_keys = set()
    all_repair_tasks = []
    for task in missing_tasks + incomplete_tasks:  # Missing first!
        key = task.key()
        if key not in seen_keys:
            seen_keys.add(key)
            all_repair_tasks.append(task)

    if not all_repair_tasks:
        console.print("[green]All results are complete! Nothing to repair.[/green]")
        return

    console.print()
    console.print(f"  Found [yellow]{len(incomplete)}[/yellow] results with missing fields")
    if missing_tasks:
        console.print(f"  Found [yellow]{len(missing_tasks)}[/yellow] completely missing results")

    # Show breakdown by model
    model_counts = Counter(t.model for t in all_repair_tasks)
    for model, count in sorted(model_counts.items()):
        console.print(f"    {model}: {count}")

    # Show breakdown by missing field (for incomplete only)
    if incomplete:
        field_counts: dict[str, int] = {"keywords": 0, "key_topic_rationale": 0, "cost": 0}
        for r in incomplete:
            if r.keywords is None or (isinstance(r.keywords, str) and not r.keywords.strip()):
                field_counts["keywords"] += 1
            if r.key_topic_rationale is None or (isinstance(r.key_topic_rationale, str) and not r.key_topic_rationale.strip()):
                field_counts["key_topic_rationale"] += 1
            if r.cost is None:
                field_counts["cost"] += 1
        console.print("  Missing fields (incomplete rows):")
        for field, count in field_counts.items():
            console.print(f"    {field}: {count}")

    if dry_run:
        if limit and len(all_repair_tasks) > limit:
            console.print(f"  With -n {limit}: would process {limit}, {len(all_repair_tasks) - limit} remaining")
        console.print()
        console.print("[dim]Dry run - no changes made.[/dim]")
        return

    console.print()

    tasks = all_repair_tasks

    # Apply limit if specified
    if limit and len(tasks) > limit:
        remaining = len(tasks) - limit
        tasks = tasks[:limit]
        console.print(f"  Limiting to {limit} tasks ({remaining} remaining)")
    console.print()
    console.print(f"[bold]Processing {len(tasks)} tasks...[/bold]")
    console.print(f"[dim]  (saving every {checkpoint} completions)[/dim]")

    # Set up error logging
    actual_log_file = log_file if log_file else Path("repair_errors.log")
    error_logger = ErrorLogger(actual_log_file)
    console.print(f"[dim]  (errors logged to {actual_log_file})[/dim]")
    console.print()

    # Create display and results collector
    display = ProgressDisplay(console=console)
    collector = ResultsCollector(output_file, existing_results, checkpoint_interval=checkpoint, only_completed=True)

    def on_task_complete(task: ProcessingTask, result: ProcessingResult) -> None:
        """Handle task completion: update display, collect results, log errors."""
        display.on_task_complete(task, result)
        collector.on_complete(task, result)
        error_logger.log_error(task, result)

    # Process tasks
    asyncio.run(_repair_async(tasks, concurrency, display, collector, on_task_complete, existing_results, output_file, error_logger))


async def _repair_async(
    tasks: list[ProcessingTask],
    concurrency: int,
    display: ProgressDisplay,
    collector: ResultsCollector,
    on_task_complete,
    existing_results: list[ProcessingResult],
    output_file: Path,
    error_logger: ErrorLogger,
):
    """Async implementation of the repair command."""
    interrupted = False
    async with OpenRouterClient() as client:
        display.start(len(tasks))

        try:
            results = await process_batch(
                client=client,
                tasks=tasks,
                concurrency=concurrency,
                on_start=display.on_task_start,
                on_complete=on_task_complete,
                on_stats_update=display.update_stats,
            )
        except KeyboardInterrupt:
            interrupted = True
            results = collector.get_results()
            console.print()
            console.print("[yellow]Interrupted! Saving progress...[/yellow]")
        finally:
            display.stop()
            collector.save()

    # Merge and save final results (only replace with completed results to preserve old data)
    all_results = merge_results(existing_results, results, only_completed=True)

    console.print()
    console.print("Saving results...")
    save_results(all_results, output_file)
    updated_count = sum(1 for r in results if r.status == "completed")
    total_in_file = sum(1 for r in all_results if r.status == "completed")
    console.print(f"  Updated {updated_count} rows ({total_in_file} total in {output_file})")

    if interrupted:
        console.print("[yellow]Repair interrupted. Run again to continue.[/yellow]")
        return

    # Print summary
    completed = sum(1 for r in results if r.status == "completed")
    failed = sum(1 for r in results if r.status == "failed")
    stats = ProcessingStats(
        total=len(tasks),
        completed=completed,
        failed=failed,
    )
    display.print_summary(stats, results)

    # Note about error log
    if error_logger.error_count > 0:
        console.print(f"[yellow]{error_logger.error_count} errors logged to {error_logger.log_file}[/yellow]")

    # Verify no incomplete results remain
    final_results = load_existing_results(output_file)
    still_incomplete = find_incomplete_results(final_results)
    if still_incomplete:
        console.print(f"[yellow]Warning:[/yellow] {len(still_incomplete)} results still have missing fields.")
        console.print("Run repair again to retry failed items.")


@app.command()
def jobs(
    delete: Annotated[
        str | None,
        typer.Option("--delete", "-d", help="Delete job for specified input file."),
    ] = None,
):
    """List active jobs or delete a job.

    Example usage:

        abstract-analyzer jobs

        abstract-analyzer jobs --delete "abstracts.xlsx"
    """
    if delete:
        if delete_job(delete):
            console.print(f"[green]Deleted job for '{delete}'[/green]")
        else:
            console.print(f"[yellow]No job found for '{delete}'[/yellow]")
        return

    # List all jobs
    active_jobs = list_jobs()
    if not active_jobs:
        console.print("[dim]No active jobs.[/dim]")
        return

    table = Table(title="Active Jobs")
    table.add_column("Input File", style="cyan")
    table.add_column("Output File", style="white")
    table.add_column("Models", style="magenta")
    table.add_column("Runs", style="dim")
    table.add_column("Created", style="dim")
    table.add_column("Updated", style="dim")

    for job in active_jobs:
        models_str = ", ".join(m.split("/")[-1] for m in job.models)
        table.add_row(
            Path(job.input_file).name,
            Path(job.output_file).name,
            models_str,
            str(job.runs_per_model),
            job.created_at.strftime("%Y-%m-%d %H:%M"),
            job.updated_at.strftime("%Y-%m-%d %H:%M"),
        )

    console.print(table)


async def _run_async(job: JobConfig):
    """Async implementation of the run/resume command."""
    input_file = Path(job.input_file)
    output_file = Path(job.output_file)

    # Verify input file hasn't been modified since job started (Fix 9.2)
    if job.input_file_hash:
        current_hash = _compute_file_hash(input_file)
        if current_hash != job.input_file_hash:
            console.print("[yellow]Warning:[/yellow] Input file has been modified since job started.")
            console.print("Row numbers may not match existing results.")
            console.print("Delete the job and start fresh if this is intentional.")
            raise typer.Exit(1)

    # Load all abstracts (limit is applied after filtering for resume)
    console.print("Loading abstracts...")
    abstracts = load_abstracts(input_file)
    console.print(f"  Loaded {len(abstracts)} abstracts")

    if not abstracts:
        console.print("[yellow]No abstracts found in input file.[/yellow]")
        delete_job(job.input_file)
        return

    # Generate all tasks
    tasks = generate_tasks(abstracts, job.models, job.runs_per_model)
    console.print(f"  Generated {len(tasks)} tasks")

    # Handle resume - always check for existing results
    existing_results: list[ProcessingResult] = []
    if output_file.exists():
        console.print("Loading existing results...")
        existing_results = load_existing_results(output_file)
        console.print(f"  Found {len(existing_results)} existing results")

        # Check for model consistency (Fix 4.3)
        if existing_results:
            existing_models = set(r.model for r in existing_results)
            new_models = set(job.models)
            if existing_models != new_models and not existing_models.issubset(new_models):
                console.print("[yellow]Warning:[/yellow] Output file has results from different models.")
                console.print(f"  Existing: {', '.join(sorted(existing_models))}")
                console.print(f"  Current job: {', '.join(sorted(new_models))}")
                console.print("Delete output file or job to start fresh.")
                raise typer.Exit(1)

        original_count = len(tasks)
        tasks = filter_tasks_for_resume(tasks, existing_results)
        skipped = original_count - len(tasks)
        console.print(f"  Skipping {skipped} completed tasks")

    if not tasks:
        console.print("[green]All tasks already completed![/green]")
        delete_job(job.input_file)
        console.print("[dim]Job removed.[/dim]")
        return

    # Apply batch limit by abstracts (not tasks)
    # -n 100 means "process 100 abstracts" which is 100 * num_models * runs_per_model tasks
    if job.limit:
        # Get unique row numbers from remaining tasks, preserving order
        seen_rows: set[int] = set()
        unique_rows: list[int] = []
        for task in tasks:
            if task.abstract.row not in seen_rows:
                seen_rows.add(task.abstract.row)
                unique_rows.append(task.abstract.row)

        if len(unique_rows) > job.limit:
            # Take first N rows and filter tasks to only those rows
            rows_to_process = set(unique_rows[:job.limit])
            remaining_rows = len(unique_rows) - job.limit
            tasks = [t for t in tasks if t.abstract.row in rows_to_process]
            console.print(f"  Limiting to {job.limit} abstracts ({len(tasks)} tasks), {remaining_rows} abstracts remaining")

    console.print()
    console.print(f"[bold]Processing {len(tasks)} tasks...[/bold]")
    console.print(f"[dim]  (saving every {CHECKPOINT_INTERVAL} completions)[/dim]")
    console.print()

    # Create display and results collector
    display = ProgressDisplay(console=console)
    collector = ResultsCollector(output_file, existing_results)

    def on_task_complete(task: ProcessingTask, result: ProcessingResult) -> None:
        """Handle task completion: update display and collect results."""
        display.on_task_complete(task, result)
        collector.on_complete(task, result)

    # Create client and process
    interrupted = False
    async with OpenRouterClient() as client:
        display.start(len(tasks))

        try:
            results = await process_batch(
                client=client,
                tasks=tasks,
                concurrency=job.concurrency,
                on_start=display.on_task_start,
                on_complete=on_task_complete,
                on_stats_update=display.update_stats,
            )
        except KeyboardInterrupt:
            interrupted = True
            results = collector.get_results()
            console.print()
            console.print("[yellow]Interrupted! Saving progress...[/yellow]")
        finally:
            display.stop()
            # Always save on exit (final save or interrupt save)
            collector.save()

    # Combine with existing results (new results replace old failed attempts)
    all_results = merge_results(existing_results, results)

    # Save results (final save to ensure everything is written)
    console.print()
    console.print("Saving results...")
    save_results(all_results, output_file)
    completed_in_file = sum(1 for r in all_results if r.status == "completed")
    console.print(f"  Saved {completed_in_file} results to {output_file}")

    # Update job timestamp
    update_job_timestamp(job.input_file)

    if interrupted:
        console.print("[yellow]Job interrupted. Use 'resume' to continue.[/yellow]")
        return

    # Check if job is complete
    completed_count = sum(1 for r in all_results if r.status == "completed")
    total_expected = len(abstracts) * len(job.models) * job.runs_per_model
    job_complete = completed_count >= total_expected

    if job_complete:
        delete_job(job.input_file)
        console.print("[dim]Job completed and removed.[/dim]")

    # Print summary
    completed = sum(1 for r in results if r.status == "completed")
    failed = sum(1 for r in results if r.status == "failed")
    stats = ProcessingStats(
        total=len(tasks),
        completed=completed,
        failed=failed,
        skipped=len(existing_results),
    )
    display.print_summary(stats, results)


@app.command()
def info():
    """Show information about the tool and configuration."""
    console.print(f"[bold]SPSP Abstract Analyzer[/bold] v{__version__}")
    console.print()
    console.print("[bold]Configuration:[/bold]")
    console.print(f"  API Base URL: {OPENROUTER_BASE_URL}")
    console.print(
        f"  API Key: {'[green]configured[/green]' if OPENROUTER_API_KEY else '[red]not set[/red]'}"
    )
    console.print()
    console.print("[bold]Defaults:[/bold]")
    console.print(f"  Concurrency: {DEFAULT_CONCURRENCY}")
    console.print(f"  Runs per model: {DEFAULT_RUNS_PER_MODEL}")
    console.print(f"  Input file: {DEFAULT_INPUT_FILE}")
    console.print(f"  Output file: {DEFAULT_OUTPUT_FILE}")


if __name__ == "__main__":
    app()
