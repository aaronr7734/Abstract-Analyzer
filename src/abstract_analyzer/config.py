"""Configuration and settings."""

import os
from pathlib import Path

from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# API Configuration
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

# Default settings
DEFAULT_CONCURRENCY = 50
DEFAULT_RUNS_PER_MODEL = 1
CHECKPOINT_INTERVAL = 50  # Save results every N completions
DEFAULT_INPUT_FILE = "SPSP Conference Abstracts--Final.xlsx"
DEFAULT_OUTPUT_FILE = "results.xlsx"
DEFAULT_MODELS = [
    "anthropic/claude-haiku-4.5",
    "google/gemini-3-flash-preview",
    "openai/gpt-5-mini",
]

# Retry settings
MAX_RETRIES = 5
RETRY_MIN_WAIT = 1  # seconds
RETRY_MAX_WAIT = 60  # seconds

# Project paths
PROJECT_ROOT = Path(__file__).parent.parent.parent
PROMPTS_DIR = PROJECT_ROOT / "prompts"
SYSTEM_PROMPT_PATH = PROMPTS_DIR / "system_prompt.md"
JOBS_DIR = PROJECT_ROOT / ".jobs"
