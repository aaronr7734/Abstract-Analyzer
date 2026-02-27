# SPSP Abstract Analyzer

A command-line tool for analyzing conference abstracts from the Society for Personality and Social Psychology (SPSP). It sends abstracts through multiple large language models via [OpenRouter](https://openrouter.ai/), collects structured ratings, and outputs the results to Excel.

This tool was developed to support the research behind *Quantifying the Health of SPSP with Large Language Models* by Nathan Honeycutt (SPSP 2026).

## How It Works

The analyzer reads abstracts from an Excel file and sends each one to one or more LLMs. Each model returns a structured JSON rating based on the system prompt in `prompts/system_prompt.md`. Results are written to an output Excel file.

Key design choices:

- **Multi-model**: Run the same abstracts through different models (e.g., Claude, Gemini, GPT) to compare or aggregate ratings.
- **Multi-run**: Run each model multiple times per abstract to assess consistency.
- **Resumable**: Processing state is tracked via job files. If interrupted, pick up where you left off.
- **Concurrent**: Processes many abstracts in parallel with configurable concurrency limits.

## Prerequisites

- Python 3.12 or higher ([installation guide](https://realpython.com/installing-python/) if you're new to Python)
- An [OpenRouter](https://openrouter.ai/) API key
- Familiarity with command-line tools

## Setup

These instructions are minimal. Using a virtual environment is recommended but not documented here.

1. Clone the repository:

```bash
git clone https://github.com/aaronr7734/Abstract-Analyzer.git
cd Abstract-Analyzer
```

2. Install the package:

```bash
pip install -e .
```

3. Copy the environment template and add your API key:

```bash
cp .env.example .env
```

Then edit `.env` and replace `your-api-key-here` with your [OpenRouter API key](https://openrouter.ai/keys).

## Usage

### Starting a new run

```bash
abstract-analyzer run -i abstracts.xlsx -o results.xlsx
```

This processes all abstracts using the default models (Claude Haiku 4.5, Gemini 3 Flash, GPT-5 Mini). You can specify different models, limit the batch size, or adjust concurrency:

```bash
abstract-analyzer run -i abstracts.xlsx -o results.xlsx \
    -m "anthropic/claude-haiku-4.5,openai/gpt-5-mini" \
    -n 100 \
    -c 25 \
    -r 3
```

| Flag | Description | Default |
|------|-------------|---------|
| `-i` | Input Excel file | `SPSP Conference Abstracts--Final.xlsx` |
| `-o` | Output Excel file | `results.xlsx` |
| `-m` | Comma-separated model list | Claude Haiku 4.5, Gemini 3 Flash, GPT-5 Mini |
| `-n` | Max abstracts to process this session | All |
| `-c` | Concurrent API requests | 50 |
| `-r` | Runs per model | 1 |

### Resuming an interrupted run

```bash
abstract-analyzer resume "abstracts.xlsx"
```

Picks up where you left off. You can override concurrency or batch limit for the session:

```bash
abstract-analyzer resume "abstracts.xlsx" -n 100 -c 25
```

### Repairing incomplete results

If some results are missing fields (e.g., due to API errors), the repair command re-processes only those rows:

```bash
abstract-analyzer repair -o results.xlsx -i abstracts.xlsx
```

Use `--dry-run` to preview what would be repaired without making changes.

### Managing jobs

```bash
abstract-analyzer jobs              # List active jobs
abstract-analyzer jobs -d "file"    # Delete a job
```

### Viewing configuration

```bash
abstract-analyzer info
```

## Input Format

The input Excel file should contain the following columns (matched case-insensitively):

- **Row** — A unique row identifier
- **Year** — Conference year
- **Session Title** — Session name or category
- **Individual Talk Title** — Title of the specific talk
- **Abstract** — Full abstract text

## Output Format

The output Excel file contains the original input columns plus model ratings and metadata. Each row represents one abstract scored by one model in one run. The specific rating fields are defined by the system prompt in `prompts/system_prompt.md`.


