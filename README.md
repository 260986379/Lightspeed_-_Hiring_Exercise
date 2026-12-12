# Feedback Pipeline

## Setup

1. Create the environment: `python -m venv .venv` then `.\.venv\Scripts\Activate.ps1`
2. Install dependencies: `pip install -r requirements.txt`
3. Copy `.env.example` to `.env` and add your API key (git ignores `.env`):

   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ```

   The pipeline loads it with python-dotenv (`pipeline/settings.py`). Never put the key in code.

## How to run

## Architecture

## Assumptions
