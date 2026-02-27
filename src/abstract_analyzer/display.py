"""Rich terminal UI for displaying progress."""

import random
from typing import Any, TypedDict

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from rich.table import Table

from .models import ProcessingResult, ProcessingStats, ProcessingTask
from .utils import extract_model_name

# Display configuration constants
MAX_RECENT_COMPLETIONS = 5
# Buffer at 2x display size to reduce list trimming frequency
MAX_COMPLETIONS_BUFFER = MAX_RECENT_COMPLETIONS * 2
DEFAULT_TRUNCATE_LENGTH = 30
SNIPPET_WORD_COUNT = 4
REFRESH_RATE = 4
MAX_ACTIVE_DISPLAY = 10


class ActiveTaskInfo(TypedDict):
    """Type for active task tracking."""

    row: int
    title: str
    model: str
    run: int


class CompletionInfo(TypedDict):
    """Type for recent completion tracking."""

    row: int
    model: str
    status: str
    snippet: str


class ModelStats(TypedDict):
    """Type for per-model statistics."""

    completed: int
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    cost: float


def _format_status(status: str) -> str:
    if status == "completed":
        return "[green]done[/green]"
    return "[red]failed[/red]"


class ProgressDisplay:
    """Live terminal display for processing progress."""

    def __init__(self, console: Console | None = None):
        self.console = console or Console()
        self._active_tasks: dict[tuple[int, str, int], ActiveTaskInfo] = {}
        self._recent_completions: list[CompletionInfo] = []
        self._stats = ProcessingStats()

        # Progress bar for overall progress
        self._progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold blue]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TextColumn("[dim]|[/dim]"),
            TimeElapsedColumn(),
            TextColumn("[dim]|[/dim]"),
            TimeRemainingColumn(),
            console=self.console,
        )
        self._progress_task_id: int | None = None

        # Live display
        self._live: Live | None = None

    def _truncate(self, text: str, max_len: int = DEFAULT_TRUNCATE_LENGTH) -> str:
        if len(text) <= max_len:
            return text
        return text[: max_len - 3] + "..."

    def _get_random_snippet(self, text: str | None) -> str:
        if not text:
            return ""
        words = text.split()
        if len(words) <= SNIPPET_WORD_COUNT:
            return text
        start = random.randint(0, len(words) - SNIPPET_WORD_COUNT)
        return " ".join(words[start : start + SNIPPET_WORD_COUNT]) + "..."

    def _build_display(self) -> Group:
        components = []

        # Stats panel
        stats_text = (
            f"[green]Completed:[/green] {self._stats.completed}  "
            f"[red]Failed:[/red] {self._stats.failed}  "
            f"[yellow]Pending:[/yellow] {self._stats.pending}"
        )
        components.append(Panel(stats_text, title="Statistics", border_style="dim"))

        # Progress bar
        components.append(self._progress)

        # Active tasks table
        if self._active_tasks:
            table = Table(title="Active Tasks", expand=True, border_style="blue")
            table.add_column("Row", style="cyan", width=6)
            table.add_column("Title", style="white", width=25)
            table.add_column("Model", style="magenta", width=20)
            table.add_column("Run", style="dim", width=4)
            table.add_column("Status", style="yellow", width=12)

            for _, task_info in list(self._active_tasks.items())[:MAX_ACTIVE_DISPLAY]:
                table.add_row(
                    str(task_info["row"]),
                    self._truncate(task_info["title"], 25),
                    extract_model_name(task_info["model"]),
                    str(task_info["run"]),
                    "[yellow]processing...[/yellow]",
                )
            components.append(table)

        # Recent completions table
        if self._recent_completions:
            recent_table = Table(
                title="Recent Completions", expand=True, border_style="green"
            )
            recent_table.add_column("Row", style="cyan", width=6)
            recent_table.add_column("Model", style="magenta", width=15)
            recent_table.add_column("Status", width=10)
            recent_table.add_column("Snippet", style="dim", width=40)

            for comp in self._recent_completions[-MAX_RECENT_COMPLETIONS:]:
                recent_table.add_row(
                    str(comp["row"]),
                    extract_model_name(comp["model"]),
                    _format_status(comp["status"]),
                    self._truncate(comp.get("snippet", ""), 40),
                )
            components.append(recent_table)

        return Group(*components)

    def start(self, total: int):
        self._stats.total = total
        self._progress_task_id = self._progress.add_task(
            "Processing abstracts", total=total
        )
        self._live = Live(
            self._build_display(),
            console=self.console,
            refresh_per_second=REFRESH_RATE,
        )
        self._live.start()

    def stop(self) -> None:
        if self._live:
            self._live.stop()
            self._live = None

    def update_stats(self, stats: ProcessingStats):
        self._stats = stats
        if self._progress_task_id is not None:
            self._progress.update(
                self._progress_task_id,
                completed=stats.completed + stats.failed + stats.skipped,
            )
        self._refresh()

    def on_task_start(self, task: ProcessingTask):
        self._active_tasks[task.key()] = {
            "row": task.abstract.row,
            "title": task.abstract.talk_title,
            "model": task.model,
            "run": task.run,
        }
        self._refresh()

    def on_task_complete(self, task: ProcessingTask, result: ProcessingResult):
        self._active_tasks.pop(task.key(), None)

        # Get a snippet from the rationale if available
        snippet = ""
        if result.status == "completed" and result.political_valence5_rationale:
            snippet = self._get_random_snippet(result.political_valence5_rationale)
        elif result.status == "failed" and result.error_message:
            snippet = self._truncate(result.error_message, 40)

        self._recent_completions.append(
            {
                "row": result.row,
                "model": result.model,
                "status": result.status,
                "snippet": snippet,
            }
        )

        # Keep only recent completions
        if len(self._recent_completions) > MAX_COMPLETIONS_BUFFER:
            self._recent_completions = self._recent_completions[-MAX_RECENT_COMPLETIONS:]

        self._refresh()

    def _refresh(self) -> None:
        if self._live:
            self._live.update(self._build_display())

    def print_summary(self, stats: ProcessingStats, results: list[ProcessingResult] | None = None):
        self.console.print()

        # Task summary
        self.console.print(
            Panel(
                f"[bold green]Processing Complete![/bold green]\n\n"
                f"[bold]Tasks:[/bold]\n"
                f"  Total: {stats.total}\n"
                f"  Completed: [green]{stats.completed}[/green]\n"
                f"  Failed: [red]{stats.failed}[/red]\n"
                f"  Skipped: [yellow]{stats.skipped}[/yellow]",
                title="Summary",
                border_style="green",
            )
        )

        # Per-model cost breakdown
        if results:
            self._print_cost_breakdown(results)

    def _print_cost_breakdown(self, results: list[ProcessingResult]):
        """Print cost breakdown by model."""
        # Aggregate stats by model
        model_stats: dict[str, dict[str, Any]] = {}
        for r in results:
            if r.status != "completed":
                continue
            model = r.model
            if model not in model_stats:
                model_stats[model] = {
                    "completed": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "cached_tokens": 0,
                    "cost": 0.0,
                }
            model_stats[model]["completed"] += 1
            model_stats[model]["prompt_tokens"] += r.prompt_tokens or 0
            model_stats[model]["completion_tokens"] += r.completion_tokens or 0
            model_stats[model]["cached_tokens"] += r.cached_tokens or 0
            model_stats[model]["cost"] += r.cost or 0.0

        if not model_stats:
            return

        # Build table
        table = Table(title="Cost Breakdown by Model", border_style="cyan")
        table.add_column("Model", style="magenta")
        table.add_column("Tasks", justify="right")
        table.add_column("Prompt", justify="right")
        table.add_column("Completion", justify="right")
        table.add_column("Cached", justify="right")
        table.add_column("Cache %", justify="right")
        table.add_column("Cost", justify="right", style="green")

        # Totals
        total_completed = 0
        total_prompt = 0
        total_completion = 0
        total_cached = 0
        total_cost = 0.0

        for model, stats in sorted(model_stats.items()):
            prompt = stats["prompt_tokens"]
            cached = stats["cached_tokens"]
            cache_pct = (cached / prompt * 100) if prompt > 0 else 0.0

            table.add_row(
                extract_model_name(model),
                str(stats["completed"]),
                f"{prompt:,}",
                f"{stats['completion_tokens']:,}",
                f"{cached:,}",
                f"{cache_pct:.1f}%",
                f"${stats['cost']:.4f}",
            )

            total_completed += stats["completed"]
            total_prompt += prompt
            total_completion += stats["completion_tokens"]
            total_cached += cached
            total_cost += stats["cost"]

        # Add totals row
        total_cache_pct = (total_cached / total_prompt * 100) if total_prompt > 0 else 0.0
        table.add_section()
        table.add_row(
            "[bold]Total[/bold]",
            f"[bold]{total_completed}[/bold]",
            f"[bold]{total_prompt:,}[/bold]",
            f"[bold]{total_completion:,}[/bold]",
            f"[bold]{total_cached:,}[/bold]",
            f"[bold]{total_cache_pct:.1f}%[/bold]",
            f"[bold green]${total_cost:.4f}[/bold green]",
        )

        self.console.print()
        self.console.print(table)

    def __enter__(self) -> "ProgressDisplay":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()
