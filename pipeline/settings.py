"""Load secrets from .env. The API key never lives in code."""
import os

from dotenv import load_dotenv

load_dotenv()


def get_api_key() -> str:
    key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set. Add it to .env (see README).")
    return key
