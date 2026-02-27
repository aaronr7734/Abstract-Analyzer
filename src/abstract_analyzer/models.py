"""Pydantic models for abstract analysis data."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import AliasChoices, BaseModel, Field


class AbstractRating(BaseModel):
    """Rating output from LLM for a single abstract.

    This model defines the structured output format that the LLM must return
    when analyzing an abstract.
    """

    political_valence5_score: int = Field(
        ...,
        ge=-2,
        le=2,
        description=(
            "Integer score for Political/ideological Valence. Scale: -2 (Strongly Conservative), "
            "-1 (Moderately Conservative), 0 (Neutral/Balanced/No Political Content), "
            "+1 (Moderately Liberal/Progressive), +2 (Strongly Liberal/Progressive)."
        )
    )

    political_valence5_rationale: str = Field(
        ...,
        max_length=1000,
        description=(
            "Synthesized rationale (up to 3 sentences) justifying the political valence score, "
            "citing abstract evidence. If score is 0, specify if due to balanced viewpoints or "
            "a complete absence of political content."
        )
    )

    activism_bin: int = Field(
        ...,
        ge=0,
        le=1,
        description=(
            "Binary variable for whether the research (not implications from the research) is "
            "explicitly framed or aimed at producing social, political, or institutional change "
            "(e.g., intervention goals, or reducing, combating, or addressing social problems as "
            "an end goal) (1), or whether it is explicitly framed as explanation or prediction "
            "(e.g., explanation, measurement, theory-testing--even if politically charged) (0)."
        )
    )

    activism_rationale: str = Field(
        ...,
        max_length=1000,
        description="Synthesized rationale (up to 3 sentences) justifying the activism bin score."
    )

    normative_framing_score: int = Field(
        ...,
        ge=0,
        le=2,
        description=(
            "Integer score for Normative Framing. Scale: 0 = no evaluative, moral, or value-laden "
            "language--purely descriptive and explanatory. 1 = Evaluative language implying "
            "desirability or undesirability without explicit moral judgement (e.g., harmful, "
            'beneficial, "problematic"). 2 = Explicit, value-laden normative framing and moral '
            "judgement (e.g., good or bad, right or wrong, injustice, oppression moral failure)."
        )
    )

    normative_rationale: str = Field(
        ...,
        max_length=1000,
        description="Synthesized rationale (up to 3 sentences) justifying the normative framing score.",
        validation_alias=AliasChoices("normative_rationale", "normative_framing_rationale"),
    )

    key_topic: str = Field(
        ...,
        max_length=200,
        description=(
            "A concise phrase (approx. 3-7 words) or a single sentence summarizing the primary "
            "key topic. Identify the most specific and central topic discernible."
        )
    )

    key_topic_rationale: str = Field(
        ...,
        max_length=1000,
        description=(
            "Synthesized rationale (up to 3 sentences) for identifying this key topic/domain, "
            "referencing specific terms or themes from the abstract."
        )
    )

    keywords: list[str] = Field(
        ...,
        min_length=3,
        max_length=5,
        description=(
            "A list of 3-5 specific keywords or short phrases that capture the core topics of "
            "the abstract. These should be suitable for filtering and categorization and should "
            "not be overly broad."
        )
    )


class AbstractInput(BaseModel):
    """Input data for a single abstract from the Excel file."""

    row: int = Field(..., description="Original row number from input file")
    year: int = Field(..., description="Conference year")
    session_title: str = Field(..., description="Session name/category")
    talk_title: str = Field(..., description="Individual talk title")
    abstract_text: str = Field(..., description="Full abstract text")


class ProcessingResult(BaseModel):
    """Complete result for a single processing task (abstract + model + run)."""

    # Input data
    row: int
    year: int
    session_title: str
    talk_title: str
    abstract_text: str

    # Processing metadata
    model: str
    run: int
    status: Literal["completed", "failed"]
    timestamp: datetime
    error_message: str | None = None

    # Rating results (None if failed)
    political_valence5_score: int | None = None
    political_valence5_rationale: str | None = None
    activism_bin: int | None = None
    activism_rationale: str | None = None
    normative_framing_score: int | None = None
    normative_rationale: str | None = None
    key_topic: str | None = None
    key_topic_rationale: str | None = None
    keywords: str | None = None  # Stored as comma-separated string in Excel

    # Usage/cost data (None if failed)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    cost: float | None = None


@dataclass
class UsageData:
    """Token usage and cost data from an API response."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    cost: float = 0.0


@dataclass
class ProcessingTask:
    """A single processing task (abstract + model + run)."""

    abstract: AbstractInput
    model: str
    run: int

    def key(self) -> tuple[int, str, int]:
        """Get unique key for this task (row, model, run)."""
        return (self.abstract.row, self.model, self.run)


@dataclass
class ProcessingStats:
    """Statistics for the current processing batch."""

    total: int = 0
    completed: int = 0
    failed: int = 0
    skipped: int = 0

    # Cost aggregation
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_cached_tokens: int = 0
    total_cost: float = 0.0

    @property
    def pending(self) -> int:
        return self.total - self.completed - self.failed - self.skipped

    @property
    def progress_percent(self) -> float:
        if self.total == 0:
            return 0.0
        return (self.completed + self.failed + self.skipped) / self.total * 100

    @property
    def cache_hit_rate(self) -> float:
        """Percentage of prompt tokens served from cache."""
        if self.total_prompt_tokens == 0:
            return 0.0
        return self.total_cached_tokens / self.total_prompt_tokens * 100
