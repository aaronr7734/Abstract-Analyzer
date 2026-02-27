"""Prompt template handling."""

from typing import Any

from .config import SYSTEM_PROMPT_PATH

# Marker that separates static instructions from dynamic abstract section
ABSTRACT_SECTION_MARKER = "## Abstract to Analyze"


def load_system_prompt() -> str:
    """Load the system prompt template from prompts/system_prompt.md."""
    if not SYSTEM_PROMPT_PATH.exists():
        raise FileNotFoundError(f"System prompt not found at {SYSTEM_PROMPT_PATH}")
    return SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")


def load_prompt_parts() -> tuple[str, str]:
    """Load system prompt as (static_instructions, abstract_template).

    Splits at the '## Abstract to Analyze' marker.
    """
    full_text = load_system_prompt()
    parts = full_text.split(ABSTRACT_SECTION_MARKER)
    if len(parts) != 2:
        raise ValueError(f"System prompt must contain exactly one '{ABSTRACT_SECTION_MARKER}' marker")
    instructions = parts[0].strip()
    abstract_template = ABSTRACT_SECTION_MARKER + parts[1]
    return instructions, abstract_template


def build_messages(
    abstract_text: str,
) -> list[dict[str, Any]]:
    """Return prompt as chat messages for OpenRouter Chat Completions API.

    Uses system message for instructions and user message for the abstract.
    Includes cache_control hint for providers that support it (e.g., Anthropic).
    """
    instructions, template = load_prompt_parts()
    abstract_section = template.format(
        abstract_text=abstract_text,
    )
    return [
        {
            "role": "system",
            "content": [
                {"type": "text", "text": instructions, "cache_control": {"type": "ephemeral", "ttl": "1h"}}
            ],
        },
        {
            "role": "user",
            "content": abstract_section,
        },
    ]
