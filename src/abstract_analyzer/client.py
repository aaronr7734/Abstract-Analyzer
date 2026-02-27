"""OpenRouter API client for abstract analysis."""

import asyncio

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI, RateLimitError
from pydantic import ValidationError
from tenacity import (
    RetryCallState,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from .config import (
    MAX_RETRIES,
    OPENROUTER_API_KEY,
    OPENROUTER_BASE_URL,
    RETRY_MAX_WAIT,
    RETRY_MIN_WAIT,
)
from .models import AbstractRating, UsageData
from .prompt import build_messages

# Transient network errors - retry with exponential backoff
NETWORK_EXCEPTIONS = (
    APIConnectionError,
    APITimeoutError,
    RateLimitError,
    TimeoutError,
    ConnectionError,
)

# All retryable exceptions (network errors + validation errors)
RETRYABLE_EXCEPTIONS = NETWORK_EXCEPTIONS + (ValidationError,)


def _custom_wait(retry_state: RetryCallState) -> float:
    """Custom wait strategy: no delay for ValidationError, exponential backoff for network errors."""
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    if isinstance(exc, ValidationError):
        return 0  # Immediate retry for validation errors
    # Exponential backoff for network errors
    return wait_exponential(min=RETRY_MIN_WAIT, max=RETRY_MAX_WAIT)(retry_state)


class OpenRouterClient:
    """Async client for OpenRouter's Responses API with structured output."""

    def __init__(self, api_key: str | None = None, base_url: str | None = None):
        """Initialize the OpenRouter client.

        Args:
            api_key: OpenRouter API key. Defaults to OPENROUTER_API_KEY env var.
            base_url: Base URL for OpenRouter API. Defaults to OPENROUTER_BASE_URL.
        """
        self.api_key = api_key or OPENROUTER_API_KEY
        if not self.api_key:
            raise ValueError(
                "OpenRouter API key is required. "
                "Set OPENROUTER_API_KEY environment variable or pass api_key parameter."
            )

        self.base_url = base_url or OPENROUTER_BASE_URL
        self._client = AsyncOpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
        )

    def _get_response_format(self) -> dict:
        """Build OpenRouter-compatible response_format with JSON schema."""
        schema = AbstractRating.model_json_schema()
        schema["additionalProperties"] = False
        return {
            "type": "json_schema",
            "json_schema": {
                "name": "AbstractRating",
                "strict": True,
                "schema": schema,
            },
        }

    @retry(
        retry=retry_if_exception_type(RETRYABLE_EXCEPTIONS),
        stop=stop_after_attempt(MAX_RETRIES),
        wait=_custom_wait,
        reraise=True,
    )
    async def analyze_abstract(
        self,
        abstract_text: str,
        model: str,
    ) -> tuple[AbstractRating, UsageData]:
        """Analyze a single abstract and return structured rating with usage data.

        Args:
            abstract_text: The abstract paragraph to analyze.
            model: OpenRouter model identifier (e.g., "openai/gpt-5-mini").
        """
        messages = build_messages(abstract_text=abstract_text)

        response = await self._client.chat.completions.create(
            messages=messages,  # type: ignore[arg-type]
            model=model,
            response_format=self._get_response_format(),  # type: ignore[arg-type]
        )

        content = response.choices[0].message.content
        if not content:
            # Include raw response details for debugging
            finish_reason = response.choices[0].finish_reason if response.choices else "unknown"
            raise ValueError(f"Empty response from LLM (finish_reason={finish_reason})")

        # Strip markdown code fences if they wrap the entire content
        # Only strip if first line is ``` and last line is ``` to avoid corrupting
        # JSON that contains ``` characters in string values
        raw_content = content  # Keep original for error reporting
        content = content.strip()
        if content.startswith("```") and content.endswith("```"):
            lines = content.split("\n")
            if len(lines) >= 3 and lines[-1].strip() == "```":
                # Remove first line (```json or ```) and last line (```)
                content = "\n".join(lines[1:-1])

        try:
            result = AbstractRating.model_validate_json(content)
        except ValidationError as e:
            # Include raw content in validation errors for debugging
            raw_preview = raw_content[:1000] + ('...' if len(raw_content) > 1000 else '')
            raise ValueError(f"Validation failed: {e.error_count()} errors. Raw response: {raw_preview}") from e

        # Extract usage data including cached tokens
        cached_tokens = 0
        if response.usage and hasattr(response.usage, 'prompt_tokens_details'):
            details = response.usage.prompt_tokens_details
            if details:
                cached_tokens = getattr(details, 'cached_tokens', 0) or 0

        usage = UsageData(
            prompt_tokens=response.usage.prompt_tokens if response.usage else 0,
            completion_tokens=response.usage.completion_tokens if response.usage else 0,
            total_tokens=response.usage.total_tokens if response.usage else 0,
            cached_tokens=cached_tokens,
            cost=getattr(response.usage, 'cost', 0.0) if response.usage else 0.0,
        )

        return result, usage

    async def close(self) -> None:
        await self._client.close()

    async def __aenter__(self) -> "OpenRouterClient":
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.close()


async def analyze_single(
    client: OpenRouterClient,
    abstract_text: str,
    model: str,
    semaphore: asyncio.Semaphore,
) -> tuple[AbstractRating | None, UsageData | None, str | None]:
    """Analyze a single abstract with concurrency control.

    Returns (rating, usage, None) on success, (None, None, error) on failure.
    """
    async with semaphore:
        try:
            rating, usage = await client.analyze_abstract(
                abstract_text=abstract_text,
                model=model,
            )
            return rating, usage, None
        except RETRYABLE_EXCEPTIONS as e:
            # Include full error details including any chained exceptions
            error_parts = [f"API error after retries: {type(e).__name__}: {e}"]
            if e.__cause__:
                error_parts.append(f"Caused by: {e.__cause__}")
            error_msg = " | ".join(error_parts)
            if len(error_msg) > 2000:
                error_msg = error_msg[:2000] + "..."
            return None, None, error_msg
        except Exception as e:
            # Unexpected errors - include full details for debugging
            error_parts = [f"Unexpected {type(e).__name__}: {e}"]
            if e.__cause__:
                error_parts.append(f"Caused by: {e.__cause__}")
            error_msg = " | ".join(error_parts)
            if len(error_msg) > 2000:
                error_msg = error_msg[:2000] + "..."
            return None, None, error_msg
